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
applAI: decide() accepts the offer instead, which creates its application, and the caller
records the send (applai.form.validation.mark_sent_outside) in the same transaction. Its label
keeps the decline and its reason, and is never a correction: it says nothing about the Triage.

fast_apply accepts the offer as interested does, and is a correction when interested would
be; the caller records fast apply on the new application (ADR 0012).
"""

from collections.abc import Collection
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from applai.models import Label, Offer, OfferState, Triage
from applai.offers.contract import offer_contract_type
from applai.offers.earlier import earlier_offers
from applai.offers.quota import Quota
from applai.offers.reread import rereadable
from applai.orchestrator import Actor, move
from applai.watch.aside import CLOSED, UNREADABLE
from applai.watch.details import ALERT_ONLY, MAX_PAGE_FAILURES
from applai.watch.glassdoor import Rating
from applai.watch.match.offer import company_names
from applai.watch.notion import SENT_STATUS

OFFER_LEVEL = "offer"


class View(StrEnum):
    TO_REVIEW = "to_review"
    LATER = "later"
    SCREENED_OUT = "screened_out"


class Place(StrEnum):
    """Where one offer stands: in a view where it waits for a decision, or why it does not."""

    TO_REVIEW = "to_review"
    LATER = "later"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    SET_ASIDE = "set_aside"
    CLOSED = "closed"  # by its site
    NOT_TRIAGED = "not_triaged"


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
    ALREADY_APPLIED = "already_applied"  # outside applAI: the offer goes to the sent applications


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
    logo: str | None  # a file name in the data directory's logos/ (applai.watch.details)
    source: str | None  # where the watch found the offer: alert_linkedin…
    state: OfferState
    score: int | None = None
    tags: dict[str, Any] | None = None
    about: str | None = None
    mission: list[str] | None = None
    pros: list[dict[str, Any]] | None = None  # text and topic; no topic before #779
    cons: list[dict[str, Any]] | None = None
    rule: str | None = None  # the rule that screened the offer out
    rule_error: str | None = (
        None  # the last error that made it unreadable (applai.watch.unreadable)
    )
    full_text_read: bool = True  # else described from its alert's fields (applai.api.browser)
    can_reread: bool = False  # the button "Relire l'offre" shows (applai.offers.reread)
    rereading: bool = False  # the extension has been asked and has not answered
    reread_error: str | None = None  # one line: why the last read again failed
    # permanent, fixed_term, internship or apprenticeship, as contract.offer_contract_type finds it
    contract_type: str | None = None
    seen_at: datetime | None = None  # when the offer was received (or added), in UTC
    # Nothing is set aside for it: the candidate decides (applai.offers.review.cards).
    earlier_application: EarlierApplication | None = None
    # The company's application quota, when company_limits.yaml sets one (applai.offers.quota).
    quota: Quota | None = None
    # The company's Glassdoor rating and page, none when none was read (applai.watch.glassdoor).
    glassdoor: Rating | None = None

    @field_serializer("seen_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Counts(BaseModel):
    """How many cards each view holds."""

    model_config = ConfigDict(from_attributes=True)

    to_review: int
    later: int
    screened_out: int


def counts(session: Session, user_id: int, min_score: int) -> Counts:
    """How many cards cards() gives for each view, without reading an offer's text."""
    triaged = Offer.state == OfferState.TRIAGED
    aside = or_(Offer.state == OfferState.SCREENED_OUT, and_(triaged, Triage.score < min_score))
    row = session.execute(
        select(
            func.count().filter(triaged, Triage.score >= min_score).label("to_review"),
            func.count().filter(Offer.state == OfferState.LATER).label("later"),
            func.count().filter(aside).label("screened_out"),
        )
        .select_from(Offer)
        .outerjoin(Triage, Triage.offer_id == Offer.id)
        .where(Offer.user_id == user_id)
    ).one()
    return Counts.model_validate(row)


def place(session: Session, user_id: int, offer_id: int, min_score: int) -> Place:
    """Where the offer stands, by the rules cards() lists it by. Raises OfferNotFound."""
    offer = session.scalar(select(Offer).where(Offer.id == offer_id, Offer.user_id == user_id))
    if offer is None:
        raise OfferNotFound(offer_id)
    # A rescued offer keeps its screened_rule: only closed_at says it is still closed.
    set_aside_closed = offer.state == OfferState.SCREENED_OUT and offer.screened_rule == CLOSED
    if offer.closed_at is not None or set_aside_closed:
        return Place.CLOSED
    match offer.state:
        case OfferState.TRIAGED:
            score = session.scalar(select(Triage.score).where(Triage.offer_id == offer_id))
            return Place.TO_REVIEW if score is not None and score >= min_score else Place.SET_ASIDE
        case OfferState.SCREENED_OUT:
            return Place.SET_ASIDE
        case OfferState.NEW | OfferState.DESCRIBED:
            return Place.NOT_TRIAGED
        case state:
            return Place(state)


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
    one sent by applAI, or one of the old workflow's offers with one of applied_statuses
    (applai.watch.notion.applied_statuses). Nothing is set aside for it.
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
    earlier = earlier_offers(session, user_id, applied_statuses)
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
    card.contract_type = offer_contract_type(offer.title, offer.contract, offer.description)
    card.seen_at = offer.received_at or offer.created_at
    from_alert = (offer.description or "").startswith(ALERT_ONLY)
    card.full_text_read = offer.page_failures < MAX_PAGE_FAILURES and not from_alert
    if offer.state == OfferState.SCREENED_OUT:
        card.rule = offer.screened_rule
        card.rule_error = offer.detail_error if card.rule == UNREADABLE else None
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
