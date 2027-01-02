"""The tables of the offers: the offer itself, its Triage card and the candidate's labels."""

from datetime import date, datetime, time
from enum import StrEnum
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, UniqueConstraint, event, inspect
from sqlalchemy.orm import Mapped, mapped_column

from applai.models.base import Base, utc_now
from applai.models.contract import offer_contract_type


class OfferState(StrEnum):
    """The states an offer can be in; the orchestrator says which moves are allowed."""

    NEW = "new"
    SCREENED_OUT = "screened_out"
    DESCRIBED = "described"
    TRIAGED = "triaged"
    ACCEPTED = "accepted"
    DECLINED = "declined"
    LATER = "later"


class OfferOrigin(StrEnum):
    """Who found an offer: applAI, the candidate by its URL, or the old workflow, read from
    Notion (ADR 0006). Only the old workflow's offers are read only."""

    APPLAI = "applai"
    MANUAL = "manual"
    OLD_WORKFLOW = "old_workflow"


class Offer(Base):
    __tablename__ = "offers"
    # The official URL identifies an offer (ADR 0006); stored as given, not normalized.
    __table_args__ = (
        UniqueConstraint("user_id", "url"),
        Index("ix_offers_user_state", "user_id", "state"),
        Index("ix_offers_user_created", "user_id", "created_at"),
        Index("ix_offers_reread_requested_at", "reread_requested_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    url: Mapped[str]
    reference: Mapped[str | None]  # the ATS's or the company's, not unique
    title: Mapped[str]
    company: Mapped[str]
    location: Mapped[str | None]  # this and contract as the source gives them
    contract: Mapped[str | None]
    # Normalized contract from title, contract and description (models.contract.offer_contract_type)
    contract_type: Mapped[str | None]
    address: Mapped[str | None]  # the page's street, postal code and city, for a letter's recipient
    work_mode: Mapped[str | None]  # remote, hybrid or onsite; none when unknown
    years_required: Mapped[int | None]
    screened_rule: Mapped[str | None]  # the rule that set it aside (applai.offers.screening)
    screen_note: Mapped[str | None]  # remote or grande_couronne: Triage marks it down
    source: Mapped[str | None]  # where the watch found it: alert_linkedin…
    board: Mapped[str | None]  # the job board its alert says it comes via (Google's)
    received_at: Mapped[datetime | None]  # when the job alert listing it was received
    description: Mapped[str | None]  # the offer's text; Triage refuses an offer without it
    salary: Mapped[str | None]  # as the offer's page gives it
    logo: Mapped[str | None]  # a file name in the data directory's logos/; none: initials
    detail_error: Mapped[
        str | None
    ]  # why the offer's page could not be read (applai.watch.details)
    detail_failed_at: Mapped[
        datetime | None
    ]  # the last of them; watch.account.linkedin_stop.end_stop alone clears it
    closed_checked_at: Mapped[datetime | None]  # when its page was last read for being closed
    closed_at: Mapped[
        datetime | None
    ]  # when the site was found to have closed it (applai.offers.closed)
    page_failures: Mapped[int] = mapped_column(server_default="0")  # by the extension
    page_failed_at: Mapped[datetime | None]  # the last of them (applai.api.browser)
    # A Google offer only LinkedIn could give, its account stopped then (applai.watch.google).
    linkedin_waited_at: Mapped[datetime | None]
    reread_requested_at: Mapped[
        datetime | None
    ]  # the button: set until it ends (applai.offers.reread)
    reread_error: Mapped[str | None]  # why the last read again failed, kept until the next
    reread_failed_at: Mapped[datetime | None]
    # When the extension notified the candidate of it, once (applai.offers.notifications).
    notified_at: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(server_default="new")
    origin: Mapped[str] = mapped_column(server_default=OfferOrigin.APPLAI)
    # The row's status in the old workflow's Notion database, as text: never a state.
    notion_status: Mapped[str | None]
    notion_sent_on: Mapped[date | None]  # the day that row says it was sent
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=utc_now, onupdate=utc_now)

    @property
    def notion_sent_at(self) -> datetime:
        """When an old workflow offer was sent: its Notion day, at noon UTC so that it is the same
        day in the candidate's time zone; without one, its last change here."""
        if self.notion_sent_on is None:
            return self.updated_at
        return datetime.combine(self.notion_sent_on, time(12))


@event.listens_for(Offer, "before_insert")
def _contract_type_on_insert(_mapper: object, _connection: object, target: Offer) -> None:
    target.contract_type = offer_contract_type(target.title, target.contract, target.description)


@event.listens_for(Offer, "before_update")
def _contract_type_on_update(_mapper: object, _connection: object, target: Offer) -> None:
    state = inspect(target)
    changed = any(
        name not in state.unloaded and state.attrs[name].history.has_changes()
        for name in ("title", "contract", "description")
    )
    if changed:
        target.contract_type = offer_contract_type(
            target.title, target.contract, target.description
        )


class Triage(Base):
    """The card the Triage agent wrote for one offer, and the agent run that wrote it.

    Its fields are those of offers.triage.CARD_SCHEMA, which the card was checked against, but
    fixed_term_months; cons may end with what code adds about a CDD's length. card_version is
    applai.offers.triage.CARD_VERSION for a card written since #1405 (it reads ai_core), 4 since
    #866 (it reads trains), 3 since #858 (it reads sells), 2 since #779 (a point carries a topic,
    a tag the offer does not give is null), 1 before: pros were plain strings then.
    """

    __tablename__ = "triages"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), unique=True)
    agent_run_id: Mapped[int] = mapped_column(ForeignKey("agent_runs.id"))
    score: Mapped[int]
    tags: Mapped[dict[str, Any]] = mapped_column(JSON)
    about: Mapped[str]
    mission: Mapped[list[str]] = mapped_column(JSON)
    pros: Mapped[list[str | dict[str, Any]]] = mapped_column(JSON)
    cons: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    card_version: Mapped[int] = mapped_column(server_default="1")
    created_at: Mapped[datetime] = mapped_column(default=utc_now)

    def card(self) -> dict[str, Any]:
        """The card as stored: the agent's, with what code added to its cons. An old pro, a
        plain string, is a pro with its text and no topic."""
        return {
            "score": self.score,
            "tags": self.tags,
            "about": self.about,
            "mission": self.mission,
            "pros": [{"text": pro} if isinstance(pro, str) else pro for pro in self.pros],
            "cons": self.cons,
        }


class Label(Base):
    """A decision the candidate recorded at a gate, with its reasons (GLOSSARY: label).

    level is "offer" (offers.review), "answers" or "cv" (texts.correct), whose labels also
    name their application. correction says the decision went against the agents' proposal.
    reasons is a list: a declined offer's or a dropped application's reasons, else empty
    (a form check's lists the fields corrected, applai.form.validation). diff is an edited answer's,
    word by word against the drafted text. An answers label names its answer_id, and a
    rejected one keeps rejected_text, the text turned down (a short letter's: the long one);
    labels from before migration 0027 have neither.
    """

    __tablename__ = "labels"
    __table_args__ = (
        Index("ix_labels_user_level_decision", "user_id", "level", "decision"),
        Index("ix_labels_application_id", "application_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), index=True)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"))
    level: Mapped[str]
    decision: Mapped[str]
    reasons: Mapped[list[str]] = mapped_column(JSON)
    note: Mapped[str | None]
    correction: Mapped[bool]
    diff: Mapped[list[dict[str, str]] | None] = mapped_column(JSON)
    answer_id: Mapped[int | None] = mapped_column(ForeignKey("draft_answers.id"))
    rejected_text: Mapped[str | None]
    passage: Mapped[str | None]  # remark on a passage of an answer (applai.texts.correct)
    keep: Mapped[bool | None]  # whether the candidate wants the remark kept for later applications
    created_at: Mapped[datetime] = mapped_column(default=utc_now)
