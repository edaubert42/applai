"""The To review gate: the cards the candidate reads, and the decisions that become labels.

cards() lists the offers of one view. decide() records the candidate's decision on an offer
as a label and moves the offer, in the caller's session, which it does not commit: a decision
the state machine refuses writes no label.

A label is a correction when it goes against the agents' proposal. Triage proposes an offer
scoring at least the review_min_score setting, and sets aside a lower one, as the first
screening sets aside the offers it screens out. So declining a proposed offer is a
correction, also after the candidate put it in later, and so is accepting an offer set
aside. Putting an offer in later never is one (ADR 0004). A decline whose only reason is
expired says nothing about the Triage, so it is not one.

A decline as already_applied, a reason that stands alone, says the candidate applied outside
ApplAI: decide() accepts the offer instead, which creates its application, and the caller
records the send (applai.validation.mark_sent_outside) in the same transaction. Its label
keeps the decline and its reason, and is never a correction: it says nothing about the Triage.

fast_apply accepts the offer as interested does, and is a correction when interested would
be; the caller records fast apply on the new application (ADR 0012).
"""

from collections.abc import Collection
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.cv import offer_contract_type
from applai.details import ALERT_ONLY, MAX_PAGE_FAILURES
from applai.glassdoor import Rating
from applai.models import Application, Label, Offer, OfferOrigin, OfferState, StateChange, Triage
from applai.notion import SENT_STATUS, company_names
from applai.orchestrator import Actor, ApplicationState, move
from applai.quota import Quota
from applai.reread import rereadable

OFFER_LEVEL = "offer"


class View(StrEnum):
    TO_REVIEW = "to_review"
    LATER = "later"
    SCREENED_OUT = "screened_out"


class Decision(StrEnum):
    INTERESTED = "interested"
    FAST_APPLY = "fast_apply"  # accepts, and authorizes the send in advance (ADR 0012)
    NOT_INTERESTED = "not_interested"
    LATER = "later"


class Reason(StrEnum):
    COMPANY = "company"
    MISSION = "mission"
    EXPERIENCE = "experience"
    SKILLS = "skills"
    SALARY = "salary"
    LOCATION = "location"
    EXPIRED = "expired"
    OTHER = "other"
    ALREADY_APPLIED = "already_applied"  # outside ApplAI: the offer goes to the sent applications


_TARGET = {
    Decision.INTERESTED: OfferState.ACCEPTED,
    Decision.FAST_APPLY: OfferState.ACCEPTED,
    Decision.NOT_INTERESTED: OfferState.DECLINED,
    Decision.LATER: OfferState.LATER,
}


class OfferNotFound(Exception):
    """No offer with this id belongs to the candidate."""


class DecisionRequest(BaseModel):
    """A decision; only a decline has reasons, at least one, and already_applied alone."""

    model_config = ConfigDict(extra="forbid")

    decision: Decision
    reasons: list[Reason] = Field(default_factory=list[Reason])
    note: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _reasons_go_with_a_decline(self) -> "DecisionRequest":
        declines = self.decision == Decision.NOT_INTERESTED
        if declines and not self.reasons:
            raise ValueError("not_interested needs at least one reason")
        if not declines and self.reasons:
            raise ValueError("only not_interested has reasons")
        if self.already_applied and len(self.reasons) > 1:
            raise ValueError("already_applied goes with no other reason")
        return self

    @property
    def already_applied(self) -> bool:
        return Reason.ALREADY_APPLIED in self.reasons

    @property
    def accepts(self) -> bool:
        """Whether the decision accepts the offer: interested, or fast_apply (ADR 0012)."""
        return self.decision in (Decision.INTERESTED, Decision.FAST_APPLY)


class EarlierApplication(BaseModel):
    """The latest application at the offer's company: its offer's title and company, its
    status (sent, or the old workflow's Notion status as written), and how many there are."""

    company: str
    title: str
    status: str
    count: int


class Card(BaseModel):
    """An offer as the candidate reads it: the Triage card, when there is one, and the rule."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    title: str
    company: str
    logo: str | None  # a file name in the data directory's logos/ (applai.details)
    source: str | None  # where the watch found the offer: alert_linkedin…
    state: OfferState
    score: int | None = None
    tags: dict[str, Any] | None = None
    about: str | None = None
    mission: list[str] | None = None
    pros: list[str] | None = None
    cons: list[dict[str, Any]] | None = None
    rule: str | None = None  # the rule that screened the offer out
    full_text_read: bool = True  # else described from its alert's fields (applai.browser)
    can_reread: bool = False  # the button "Relire l'offre" shows (applai.reread)
    rereading: bool = False  # the extension has been asked and has not answered
    reread_error: str | None = None  # one line: why the last read again failed
    # permanent, fixed_term, internship or apprenticeship, as applai.cv.offer_contract_type finds it
    contract_type: str | None = None
    seen_at: datetime | None = None  # when the offer was received (or added), in UTC
    # Nothing is set aside for it: the candidate decides (applai.review.cards).
    earlier_application: EarlierApplication | None = None
    # The company's application quota, when company_limits.yaml sets one (applai.quota).
    quota: Quota | None = None
    # The company's Glassdoor rating and page, none when none was read (applai.glassdoor).
    glassdoor: Rating | None = None

    @field_serializer("seen_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def cards(
    session: Session,
    user_id: int,
    view: View,
    min_score: int,
    applied_statuses: Collection[str] = (SENT_STATUS,),
) -> list[Card]:
    """The cards of a view: to_review best first, later newest label first, screened_out
    with the offers set aside by a rule first (newest first), then those below the threshold
    by score.

    A card whose company the candidate already applied to carries that earlier application:
    one sent by ApplAI, or one of the old workflow's offers with one of applied_statuses
    (applai.notion.applied_statuses). Nothing is set aside for it.
    """
    found = _cards(session, user_id, view, min_score)
    _mark_earlier(session, user_id, applied_statuses, found)
    return found


def _cards(session: Session, user_id: int, view: View, min_score: int) -> list[Card]:
    mine = (Offer.user_id == user_id,)
    match view:
        case View.TO_REVIEW:
            query = (
                select(Offer, Triage)
                .join(Triage, Triage.offer_id == Offer.id)
                .where(*mine, Offer.state == OfferState.TRIAGED, Triage.score >= min_score)
                .order_by(Triage.score.desc(), Offer.id)
            )
            return [
                _card(offer, triage, rereadable(offer)) for offer, triage in session.execute(query)
            ]
        case View.LATER:
            kept_at = (
                select(Label.offer_id, func.max(Label.id).label("label_id"))
                .where(Label.level == OFFER_LEVEL, Label.decision == Decision.LATER)
                .group_by(Label.offer_id)
                .subquery()
            )
            query = (
                select(Offer, Triage)
                .outerjoin(Triage, Triage.offer_id == Offer.id)
                .outerjoin(kept_at, kept_at.c.offer_id == Offer.id)
                .where(*mine, Offer.state == OfferState.LATER)
                .order_by(kept_at.c.label_id.desc(), Offer.id.desc())
            )
            return [_card(offer, triage) for offer, triage in session.execute(query)]
        case View.SCREENED_OUT:
            by_rule = session.execute(
                select(Offer, Triage)
                .outerjoin(Triage, Triage.offer_id == Offer.id)
                .where(*mine, Offer.state == OfferState.SCREENED_OUT)
                .order_by(Offer.created_at.desc(), Offer.id.desc())
            )
            below = session.execute(
                select(Offer, Triage)
                .join(Triage, Triage.offer_id == Offer.id)
                .where(*mine, Offer.state == OfferState.TRIAGED, Triage.score < min_score)
                .order_by(Triage.score.desc(), Offer.id)
            )
            return [_card(offer, triage) for offer, triage in by_rule] + [
                _card(offer, triage) for offer, triage in below
            ]


def _mark_earlier(
    session: Session, user_id: int, applied_statuses: Collection[str], found: list[Card]
) -> None:
    last_change = (
        select(StateChange.application_id, func.max(StateChange.changed_at).label("at"))
        .group_by(StateChange.application_id)
        .subquery()
    )
    sent = session.execute(
        select(Offer, func.coalesce(last_change.c.at, Application.created_at))
        .join(Application, Application.offer_id == Offer.id)
        .outerjoin(last_change, last_change.c.application_id == Application.id)
        .where(Application.user_id == user_id, Application.state == ApplicationState.SENT)
    )
    old_workflow = session.scalars(
        select(Offer).where(
            Offer.user_id == user_id,
            Offer.origin == OfferOrigin.OLD_WORKFLOW,
            Offer.notion_status.in_(applied_statuses),
        )
    )
    # By offer id: (when, offer id, offer, status); an old workflow offer has no application.
    earlier = {
        offer.id: (changed_at, offer.id, offer, str(ApplicationState.SENT))
        for offer, changed_at in sent
    }
    for offer in old_workflow:
        earlier.setdefault(offer.id, (offer.updated_at, offer.id, offer, offer.notion_status or ""))
    names = {offer_id: company_names(entry[2].company) for offer_id, entry in earlier.items()}
    for card in found:
        mine = company_names(card.company)
        same = [
            entry
            for offer_id, entry in earlier.items()
            if offer_id != card.id and mine & names[offer_id]
        ]
        if same:
            _, _, offer, status = max(same, key=lambda entry: entry[:2])
            card.earlier_application = EarlierApplication(
                company=offer.company, title=offer.title, status=status, count=len(same)
            )


def _card(offer: Offer, triage: Triage | None, can_reread: bool = False) -> Card:
    card = Card.model_validate(offer)
    card.can_reread = can_reread
    card.rereading = offer.reread_requested_at is not None
    card.contract_type = offer_contract_type(offer.title, offer.contract)
    card.seen_at = offer.received_at or offer.created_at
    from_alert = (offer.description or "").startswith(ALERT_ONLY)
    card.full_text_read = offer.page_failures < MAX_PAGE_FAILURES and not from_alert
    if offer.state == OfferState.SCREENED_OUT:
        card.rule = offer.screened_rule
    if triage is not None:
        card = card.model_copy(update=triage.card())
    return card


def decide(
    session: Session, user_id: int, offer_id: int, request: DecisionRequest, min_score: int
) -> Label:
    """Record the candidate's decision on an offer as a label, and move the offer.

    Raises OfferNotFound, and the orchestrator's TransitionError or StaleStateError for a
    decision the state machine refuses; then nothing is written.
    """
    offer = session.scalar(select(Offer).where(Offer.id == offer_id, Offer.user_id == user_id))
    if offer is None:
        raise OfferNotFound(offer_id)
    triage = session.scalar(select(Triage).where(Triage.offer_id == offer_id))
    proposed = triage is not None and triage.score >= min_score
    set_aside = offer.state == OfferState.SCREENED_OUT or (
        triage is not None and triage.score < min_score
    )
    says_nothing = set(request.reasons) in ({Reason.EXPIRED}, {Reason.ALREADY_APPLIED})
    correction = (
        request.decision == Decision.NOT_INTERESTED and proposed and not says_nothing
    ) or (request.accepts and set_aside)

    target = OfferState.ACCEPTED if request.already_applied else _TARGET[request.decision]
    move(session, offer, target, Actor.CANDIDATE)
    label = Label(
        user_id=user_id,
        offer_id=offer_id,
        level=OFFER_LEVEL,
        decision=request.decision,
        reasons=[str(reason) for reason in request.reasons],
        note=request.note,
        correction=correction,
    )
    session.add(label)
    session.flush()
    return label
