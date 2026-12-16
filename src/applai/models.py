"""The tables applAI keeps in the candidate's database.

Every row carries the user_id of the candidate it belongs to, ready for multi-user;
there is no users table yet. States are plain text; applai.orchestrator.move() is the
only way to change one, along its transition table: a state assigned on an object, or set
by an UPDATE that move() did not mark with MOVE_OPTION, is refused. Times are UTC, stored
without a time zone, which SQLite cannot keep.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Connection,
    Engine,
    Executable,
    ForeignKey,
    MetaData,
    UniqueConstraint,
    Update,
    event,
    inspect,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Mapper, mapped_column

LOCAL_USER_ID = 1  # the one candidate of a local applAI, until accounts come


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


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class Base(DeclarativeBase):
    # Named constraints, so a later migration can find them to drop or change them.
    metadata = MetaData(
        naming_convention={
            "pk": "pk_%(table_name)s",
            "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ix": "ix_%(column_0_N_label)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
        }
    )


class Offer(Base):
    __tablename__ = "offers"
    # The official URL identifies an offer (ADR 0006); stored as given, not normalized.
    __table_args__ = (UniqueConstraint("user_id", "url"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    url: Mapped[str]
    reference: Mapped[str | None]  # the ATS's or the company's, not unique
    title: Mapped[str]
    company: Mapped[str]
    location: Mapped[str | None]  # this and contract as the source gives them
    contract: Mapped[str | None]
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
    detail_failed_at: Mapped[datetime | None]  # the last of them, never cleared
    closed_checked_at: Mapped[datetime | None]  # when its page was last read for being closed
    closed_at: Mapped[
        datetime | None
    ]  # when the site was found to have closed it (applai.offers.closed)
    page_failures: Mapped[int] = mapped_column(server_default="0")  # by the extension
    page_failed_at: Mapped[datetime | None]  # the last of them (applai.form.browser)
    reread_requested_at: Mapped[
        datetime | None
    ]  # the button: set until it ends (applai.offers.reread)
    reread_error: Mapped[str | None]  # why the last read again failed, kept until the next
    reread_failed_at: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(server_default="new")
    origin: Mapped[str] = mapped_column(server_default=OfferOrigin.APPLAI)
    # The row's status in the old workflow's Notion database, as text: never a state.
    notion_status: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=_utc_now, onupdate=_utc_now)


class MailRead(Base):
    """A mail the watch has read, so it is never read again: a job alert, or any other mail, a
    reply, checked for a refusal or an acknowledgment of an application (applai.watch.replies).

    error says why an alert's offers could not be read; none means they were. agent_read says
    whether the mail_reply agent read a reply: false when no sent application named its company
    then; none for the rows from before the column, and for alerts, which count as read.
    """

    __tablename__ = "mails_read"
    __table_args__ = (UniqueConstraint("user_id", "message_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    message_id: Mapped[str]  # Graph's immutable id of the mail
    kind: Mapped[str] = mapped_column(default="alert", server_default="alert")  # or reply
    sender: Mapped[str]  # the address the mail came from
    received_at: Mapped[datetime]
    error: Mapped[str | None]
    read_at: Mapped[datetime] = mapped_column(default=_utc_now)  # or last checked, if agent_read
    agent_read: Mapped[bool | None]


class CompanyRating(Base):
    """A company's Glassdoor rating, kept once per company (applai.watch.glassdoor).

    names are the folded names the company goes by (watch.notion.company_names). The rating and
    its page are none when Glassdoor has no such company; due_at is when it is read again.
    """

    __tablename__ = "company_ratings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    company: Mapped[str]  # as the first offer wrote it
    names: Mapped[list[str]] = mapped_column(JSON)
    rating: Mapped[float | None]
    url: Mapped[str | None]
    read_at: Mapped[datetime]  # the last time it was asked, read or not
    due_at: Mapped[datetime]


class AtsSearch(Base):
    """A Google site: search on an ATS host, and when the extension last read it
    (applai.watch.ats_search). A search not read yet has no row."""

    __tablename__ = "ats_searches"
    __table_args__ = (UniqueConstraint("user_id", "query"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    query: Mapped[str]
    read_at: Mapped[datetime]


class LinkedInRead(Base):
    """One call to get_job_details on the candidate's LinkedIn MCP server (applai.watch.linkedin).

    Counted per UTC day against the daily limit, failed calls included.
    """

    __tablename__ = "linkedin_reads"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"))
    read_at: Mapped[datetime] = mapped_column(index=True)


class Scan(Base):
    """One run of the watch (applai.watch.scan): the new offers it found and each step's error.

    finished_at stays none while it runs, or if applAI stopped during it. Its times are the
    scan's clock's.
    """

    __tablename__ = "scans"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    by_hand: Mapped[bool]  # else at a slot of the schedule
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    new_offers: Mapped[int] = mapped_column(default=0)
    errors: Mapped[list[str]] = mapped_column(JSON, default=list)  # in plain words


class Application(Base):
    __tablename__ = "applications"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), unique=True)
    state: Mapped[str]
    form_url: Mapped[str | None]  # where the offer's form lives (applai.texts.capture)
    form_url_error: Mapped[str | None]  # why it was not found or read: the candidate pastes it
    # The form's fields as the extension read them (texts.capture.FormField), none until then.
    form_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    form_failures: Mapped[int] = mapped_column(server_default="0")  # by the extension
    form_failed_at: Mapped[datetime | None]  # the last of them
    form_failed_page: Mapped[int | None]  # read page by page: the page form_url_error is about
    # Why the form_reader agent failed to read the form in Chrome (texts.form_reader), until a
    # read succeeds or the candidate pastes the URL.
    form_agent_error: Mapped[str | None]
    # What the page showed, in the sentence that run wrote, when it ended with an error; cleared
    # with form_agent_error. The row shows it instead of the error's message.
    form_agent_reason: Mapped[str | None]
    # When that agent read it; none: read by the extension before (ADR 0013).
    read_in_chrome_at: Mapped[datetime | None]
    draft_error: Mapped[str | None]  # why the last Drafting failed (applai.texts.drafting)
    # In-progress rewrite whose last run partially failed: {"key": sha256, "done": [answer_id]}.
    rewrite_state: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    # Filling (form.filling): the actions planned, then what the extension reports it entered.
    fill_plan: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # The fields the plan and filled_fields index: form_fields with the add-another blocks the
    # plan adds; none until planned (form_fields then). Answers keep form_fields' indices.
    fill_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    filled_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # The form_filler's pick on each choice field and what it rests on (applai.form.form_filler).
    fill_choices: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # The fields the form_filler met past the last page of fields_to_fill, unread and unfilled,
    # each as the form_reader stores a field, with its page; none before such a fill.
    unread_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    fill_error: Mapped[str | None]  # why the last plan or fill failed, until a fill succeeds
    fill_failed_at: Mapped[datetime | None]  # the last fill the extension failed
    fill_again_at: Mapped[datetime | None]  # the candidate's ask to fill again, until it ends
    fill_count: Mapped[int] = mapped_column(server_default="0")  # the fills stored, for Review
    # Review (form.review_form): problems found on the filled form, and the run that checked it.
    review_problems: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    review_agent_run_id: Mapped[int | None] = mapped_column(
        ForeignKey("agent_runs.id", use_alter=True)
    )
    review_error: Mapped[str | None]  # why the last Review failed, until a review succeeds
    send_authorized_at: Mapped[datetime | None]  # per-application permission to send (ADR 0003)
    send_error: Mapped[str | None]  # why the extension could not submit or confirm
    # Sent by the extension without reading the tab first: its SendCorrections are unknown.
    send_read_error: Mapped[str | None]
    # Fast apply (ADR 0012): when the candidate turned it on, and the code of the problem that
    # stopped it at a gate; none while it runs, or when it is off.
    fast_apply_at: Mapped[datetime | None]
    fast_apply_stopped: Mapped[str | None]
    # The filling agent's tab, locked against sending until final validation (applai.form.browser,
    # ADR 0011), and when the extension reported the lock set in it; none once the lock ends.
    lock_tab: Mapped[int | None]
    lock_set_at: Mapped[datetime | None]
    # CV tailoring (texts.cv_tailoring): the title line kept, none for the source's; the photo
    # (with, without, unknown) and why; what Filling warns of the CV it rendered.
    cv_headline: Mapped[str | None]
    cv_photo: Mapped[str | None]
    cv_photo_reason: Mapped[str | None]
    cv_warning: Mapped[str | None]
    # Copilot (ADR 0014, applai.apply.copilot): when the candidate's click in the extension took the
    # application, the tab it came from, and the language (fr, en) and photo (auto, with,
    # without) they chose; none for an application copilot never took.
    copilot_at: Mapped[datetime | None]
    copilot_tab_id: Mapped[int | None]
    copilot_language: Mapped[str | None]
    copilot_photo: Mapped[str | None]
    # Copilot send: page reads kept until the send, unconfirmed send, and finish-by-hand.
    copilot_fields: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    copilot_send_unconfirmed_at: Mapped[datetime | None]
    copilot_send_note: Mapped[str | None]  # review_running/review_blocking at a first send click
    copilot_by_hand_at: Mapped[datetime | None]
    # Saved from the candidate's tab, for « Réessayer ». Never a correction.
    copilot_saved: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    # By hand (apply.by_hand): when the candidate added it to apply themselves; no agent runs.
    by_hand_at: Mapped[datetime | None]
    # A refusal read in a mail (applai.watch.replies): its sentence and when the mail came; on a
    # sent application, a probable one the candidate confirms. The candidate's undo clears both.
    refusal_quote: Mapped[str | None]
    refusal_received_at: Mapped[datetime | None]
    # When the candidate saw that refusal in the header; each new quote read clears it.
    refusal_seen_at: Mapped[datetime | None]
    # When the company acknowledged receipt, read in a mail (applai.watch.replies): the first
    # acknowledgment's date. A fact about the application, never a stage.
    acknowledged_at: Mapped[datetime | None]
    # The SHA-256 of each file applai check passed, the only ones applai sent keeps (form.sent).
    checked_files: Mapped[list[str] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)
    updated_at: Mapped[datetime] = mapped_column(default=_utc_now, onupdate=_utc_now)

    @property
    def fields_to_fill(self) -> list[dict[str, Any]]:
        """The fields fill_plan and filled_fields index: fill_fields once planned, else the
        form's."""
        return self.fill_fields if self.fill_fields is not None else self.form_fields or []


class CvChange(Base):
    """One change CV tailoring kept on a copy of the application's CV (applai.texts.cv_tailoring).

    op is reorder (path names a list: its items' texts, as JSON, in old and new order), reword
    (path names a bullet, new_text cites facts) or drop (a bullet). pending until the
    candidate's check.
    """

    __tablename__ = "cv_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    op: Mapped[str]
    path: Mapped[str]  # in the CV source: experience[0].bullets[2], skills…
    old_text: Mapped[str]
    new_text: Mapped[str | None]  # none for a drop
    edited_text: Mapped[str | None]  # the candidate's text for a reword; new_text stays as drafted
    facts: Mapped[list[str]] = mapped_column(JSON)  # a reword's fact ids
    status: Mapped[str] = mapped_column(server_default="pending")  # AnswerStatus values
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)


class DraftAnswer(Base):
    """One answer, or the cover letter, the Drafting agent wrote for a field of a form.

    sentences are the agent's, each {text, facts} citing validated facts (ADR 0008), and a
    letter's also {paragraph}, its index; text is them joined without the facts' ids, a
    letter's paragraphs by blank lines between its greeting and sign-off (applai.texts.drafting).
    status is pending until the candidate's label
    (applai.texts.correct); edited_text is the candidate's, when they edited it. An answer no fact
    backs has no sentence, an empty text, the status missing, and in missing what the facts do
    not say, until the candidate writes its text. An answer code copied from a base answer of
    the profile (a salary expected, a start date) has no sentence, cites no fact, and names
    that base answer in base_answer.
    """

    __tablename__ = "draft_answers"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    agent_run_id: Mapped[int | None] = mapped_column(ForeignKey("agent_runs.id"))
    kind: Mapped[str]  # question or cover_letter
    field_index: Mapped[int]  # the field of applications.form_fields it fills
    label: Mapped[str]  # the field's
    sentences: Mapped[list[dict[str, Any]]] = mapped_column(JSON)
    text: Mapped[str]
    edited_text: Mapped[str | None]
    status: Mapped[str] = mapped_column(server_default="pending")  # accepted, edited, rejected
    missing: Mapped[str | None]  # what the facts do not say, for a missing answer
    base_answer: Mapped[str | None]  # the base answer's name, for an answer copied from it
    # A letter's company is very formal: it closes formally (the candidate may switch it).
    formal: Mapped[bool] = mapped_column(server_default="0")
    # The judge's unsupported sentences, [{sentence, reason}]; None if it did not judge.
    judge_issues: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)


class SendCorrection(Base):
    """A filled field changed in the tab before the extension sent the form (form.validation):
    its label, the value filled and sent (a file's name), none sent when the read missed it."""

    __tablename__ = "send_corrections"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    label: Mapped[str]
    filled: Mapped[str]
    sent: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)


class ChoiceAnswer(Base):
    """The candidate's answer in Review to a blank required choice (applai.form.choice_answers),
    a base answer for a field with the same folded label."""

    __tablename__ = "choice_answers"
    __table_args__ = (UniqueConstraint("user_id", "folded"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    label: Mapped[str]  # as the form wrote it
    folded: Mapped[str]
    options: Mapped[list[str]] = mapped_column(JSON)


class StreetAnswer(Base):
    """The street the candidate answered in Review to a required street field no source in the
    profile fills (applai.form.street_answers): a base answer for any street field."""

    __tablename__ = "street_answers"
    __table_args__ = (UniqueConstraint("user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    value: Mapped[str]


class StateChange(Base):
    """One move of an offer, or of its application, from one state to another."""

    __tablename__ = "state_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"))
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"))
    from_state: Mapped[str | None]  # none for the first state
    to_state: Mapped[str]
    actor: Mapped[str]
    changed_at: Mapped[datetime] = mapped_column(default=_utc_now)


class AgentRun(Base):
    """One agent call, as the trace of its offer keeps it (applai.trace).

    outcome is "ok", the kind of the error, "running" while it runs, or "interrupted" when
    applAI stopped during it. A failed run has no tokens and no cost.
    """

    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int] = mapped_column(ForeignKey("offers.id"), index=True)
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"))
    agent: Mapped[str]
    model: Mapped[str]  # the model that ran, or the spec's when the run failed
    effort: Mapped[str | None]  # pinned effort for the run; none for older runs or refusals
    started_at: Mapped[datetime]
    duration_ms: Mapped[int]
    input_tokens: Mapped[int | None]  # cached input included
    output_tokens: Mapped[int | None]
    cost_usd: Mapped[float | None]  # estimated at API list price
    outcome: Mapped[str]


class Triage(Base):
    """The card the Triage agent wrote for one offer, and the agent run that wrote it.

    Its fields are those of offers.triage.CARD_SCHEMA, which the card was checked against, but
    fixed_term_months; cons may end with what code adds about a CDD's length. card_version is
    applai.offers.triage.CARD_VERSION for a card written since #866 (it reads trains), 3 since
    #858 (it reads sells), 2 since #779 (a point carries a topic, a tag the offer does not give
    is null), 1 before: pros were plain strings then.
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
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)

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
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)


class WritingRule(Base):
    """A writing rule kept from a candidate's remark on a drafted text (applai.texts.correct), or a
    general rule the candidate added in Settings, with no application and an empty passage.

    Drafting receives every rule for every later draft and rewrite, while ADR 0008 still
    holds: a rule never allows a sentence without a valid fact. The candidate lists, adds,
    edits and deletes their rules in Settings.
    """

    __tablename__ = "writing_rules"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int | None] = mapped_column(ForeignKey("applications.id"), index=True)
    passage: Mapped[str]  # empty for a general rule
    text: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(default=_utc_now)


class Supervision(Base):
    """What the supervisor did on a failed stage of an application (applai.control.supervisor):
    action "retried", "blocked", or its agent's "fixed", "refused", "failed" or "handed_over";
    the error it saw, for a mark the candidate's step, and why: the agent's words, the refusal
    or the failure. target is the answer an earlier answer fix was about, none since #589."""

    __tablename__ = "supervisions"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"), index=True)
    stage: Mapped[str]
    action: Mapped[str]
    error: Mapped[str]
    step: Mapped[str | None]
    reason: Mapped[str | None]
    target: Mapped[str | None]
    at: Mapped[datetime]


MOVE_OPTION = "applai_move"  # the execution option move() marks its own UPDATE with
_REFUSED = "a state changes only through applai.orchestrator.move()."


@event.listens_for(Offer, "before_update")
@event.listens_for(Application, "before_update")
def _refuse_a_state_set_by_hand(_: Mapper[Any], __: Connection, item: Offer | Application) -> None:
    # move() changes a state with its own UPDATE, never through an assigned attribute.
    if inspect(item).attrs.state.history.has_changes():
        raise ValueError(f"{type(item).__name__} {item.id}: {_REFUSED}")


@event.listens_for(Engine, "before_execute")
def _refuse_a_state_set_by_a_statement(
    _: Connection,
    statement: Executable,
    multiparams: Sequence[Mapping[str, Any]],
    params: Mapping[str, Any],
    execution_options: Mapping[str, Any],
) -> None:
    # Every engine's statements come here, from a session or straight on a connection.
    # Raw SQL strings do not, and applAI writes none.
    if not isinstance(statement, Update) or execution_options.get(MOVE_OPTION):
        return
    table = getattr(statement.table, "name", None)
    if table not in (Offer.__tablename__, Application.__tablename__):
        return
    # SQLAlchemy has no public way to read a statement's SET columns.
    values = statement._values or {}  # pyright: ignore[reportPrivateUsage]
    columns = {key if isinstance(key, str) else key.key for key in values}
    for parameters in (params, *multiparams):  # an UPDATE also sets the columns these name
        columns.update(parameters)
    if "state" in columns:
        raise ValueError(f"UPDATE of {table}: {_REFUSED}")
