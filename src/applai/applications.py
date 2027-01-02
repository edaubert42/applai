"""The Applications dashboard: every application, grouped by where it stands.

An application is in progress while its next move is an agent's, waiting while its next
move is the candidate's (a gate), then sent, refused (the company said no) or dropped. A
sent application with an interview recorded is in interviews instead of sent, and one
with an exchange with the company and no interview is in exchanges; one the candidate
archived is in archived instead of all three. An
offer the old workflow handles has no application: the Notion sync only reads it (ADR 0006).
It is a row of its own, in progress, with its Notion status as written; no status is guessed
to mean sent or dropped.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import BaseModel, field_serializer
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, defer

from applai.apply.by_hand import defaults
from applai.chrome.send_lock import TAB_LEFT
from applai.control.supervisor import Blocked
from applai.form.fill_queue import FORM_FILLER, TO_VALIDATE, FillWait, waiting
from applai.form.review.problems import lists_without_choices
from applai.models import (
    NO_FIELD,
    REVIEW_STOPPED,
    Application,
    DraftAnswer,
    Label,
    Offer,
    OfferOrigin,
    StateChange,
)
from applai.offers.quota import became_sent
from applai.orchestrator import ENDED_STATES, ApplicationState
from applai.rounds import Listed, Process
from applai.texts.capture import WAITING
from applai.texts.cv import Lang
from applai.texts.draft.answer import AnswerStatus
from applai.watch.glassdoor import Rating
from applai.watch.match.offer import same_form_url

_S = ApplicationState

# The states whose next move is the candidate's wait for them (orchestrator's transitions).
_WAITING = (_S.DRAFTED, _S.REVIEWED, _S.FORM_CHECKED, _S.VALIDATED)
_IN_PROGRESS = (_S.CREATED, _S.FORM_CAPTURED, _S.ANSWERS_CHECKED, _S.FILLED)
# The states with a filled form in a tab, waiting for the candidate's last click.
# The states of a form read page by page, and the errors of a sign-in page in them.
_FORM_READ = (_S.CREATED, _S.FORM_CAPTURED, _S.ANSWERS_CHECKED)
SIGN_IN = ("form_agent_sign_in", "fill_sign_in_needed", "form_sign_in_needed")
_FILLED_FORM = (_S.FILLED, _S.REVIEWED, _S.FORM_CHECKED, _S.VALIDATED)
_OUTSIDE_APPLAI = "outside_applai"  # applai.form.validation.OUTSIDE_APPLAI
AgentState = Literal["waiting", "running", "to_validate"]
ArchiveReason = Literal["company", "mission", "salary", "location", "exchange", "no_news", "other"]


def _by_hand_texts(application: Application, offer: Offer) -> dict[str, Any]:
    """A by-hand application's language and CV title, as the add answered them; none for others."""
    if application.by_hand_at is None:
        return {}
    language, cv_title = defaults(offer)
    return {"language": language, "cv_title": cv_title}


def _agent_state(application: Application, running: str | None) -> AgentState | None:
    """Where the form_filler agent stands on the application, which it fills (ADR 0013)."""
    if waiting(application):
        return "running" if running == FORM_FILLER else "waiting"
    if application.state in TO_VALIDATE:
        return "to_validate"
    return None


Code = Literal[
    "questions_missing", "sentences_flagged", "sign_in", "captcha", "closed", "no_form", "cap",
    "tab_left", "tab_unusable", "step_failed",
]  # fmt: skip


class Cause(BaseModel):
    """The one thing that blocks an application, a code the page words; count: the questions to
    complete or the sentences to check, else none."""

    code: Code
    count: int | None = None


class DuplicateOf(BaseModel):
    """The application kept when applAI dropped a row as its duplicate (offers.duplicates)."""

    id: int
    title: str
    company: str


class Row(BaseModel):
    """One application, or one offer of the old workflow, which has no application: no id.

    state is the application's state, or the Notion status as written (none when the row
    has none). changed_at is in UTC.
    """

    id: int | None
    offer_id: int
    url: str
    title: str
    company: str
    state: str | None
    origin: OfferOrigin
    changed_at: datetime
    form_url: str | None = None  # where its form lives, or why not (applai.texts.capture)
    form_url_error: str | None = None
    form_agent_error: str | None = None  # why the agent reading it in Chrome failed
    form_agent_reason: str | None = None  # what that agent saw on the page, in its own sentence
    # Required lists read without their choices: the page offers to read the form again.
    lists_without_choices: int = 0
    fill_error: str | None = (
        None  # why Filling failed: the plan, or the extension (applai.api.browser)
    )
    draft_error: str | None = None  # why Drafting failed (applai.texts.drafting)
    review_error: str | None = None  # why Review failed (applai.form.review_form)
    send_error: str | None = None  # why the extension could not send it (applai.api.browser)
    offer_closed: bool = (
        False  # the site closed the offer after it was accepted (applai.offers.closed)
    )
    running: str | None = None  # the agent running on it now (AgentRunner.running)
    agent_state: AgentState | None = None  # the form_filler agent's
    waiting_on: FillWait | None = (
        None  # the cap its waiting fill stands behind (applai.api.browser)
    )
    blocked: Blocked | None = None  # marked blocked by the supervisor, its error still there
    cause: Cause | None = None  # what blocks it, the first of the Applications table's causes
    # why the candidate dropped it (applai.form.validation) or archived it, or duplicate, when
    # applAI dropped it
    reasons: list[str] = []
    note: str | None = None  # what the candidate added to why they archived it
    duplicate_of: DuplicateOf | None = None
    # Whether the filled form's tab is open; none: not asked, or the extension has not said lately.
    tab_open: bool | None = None
    # permanent, fixed_term, internship or apprenticeship, as the review cards have it
    contract_type: str | None = None
    logo: str | None = None  # the company's logo file in logos/, as the review cards have it
    # The company's Glassdoor rating and page, none when none was read, as the review cards have it.
    glassdoor: Rating | None = None
    # Fast apply (ADR 0012): when it was turned on, in UTC, and the code of what stopped it.
    fast_apply_at: datetime | None = None
    fast_apply_stopped: str | None = None
    # Copilot (ADR 0014): when the candidate clicked in Chrome, in UTC.
    copilot_at: datetime | None = None
    # By hand (applai.apply.by_hand): when the candidate added it, in UTC; no agent runs on it.
    by_hand_at: datetime | None = None
    # Of a by-hand application only: the offer's language and the CV's title (by_hand.defaults).
    language: Lang | None = None
    cv_title: str | None = None
    # Sent outside applAI (« J'ai postulé » or « Déjà postulé »).
    sent_outside: bool = False
    # A send authorized and not yet done or failed: validated with it, the send is queued.
    send_authorized: bool = False
    # A refusal read in a mail (applai.watch.replies): its sentence and when it came, in UTC;
    # on a sent row, a probable refusal the candidate confirms.
    refusal_quote: str | None = None
    refusal_received_at: datetime | None = None
    # When the company acknowledged receipt, read in a mail (applai.watch.replies), in UTC.
    acknowledged_at: datetime | None = None
    # When the candidate recorded an interview, or a mail invited to one, in UTC.
    interview_at: datetime | None = None
    # When the candidate recorded an exchange with the company, or its first mail came, in UTC.
    exchange_at: datetime | None = None
    # Where its interview rounds say the hiring process stands, the current one's rank, how many
    # there are, each one, and the day given for an answer not come (applai.rounds.Standing).
    process: Process | None = None
    round_position: int | None = None
    round_count: int = 0
    rounds: list[Listed] = []
    answer_late: date | None = None
    # When the candidate archived it, in UTC; a refusal keeps it.
    archived_at: datetime | None = None
    # When it was sent, in UTC (offers.quota.became_sent); none for the old workflow's rows.
    sent_at: datetime | None = None
    # The day Notion says an old workflow's row was sent: changed_at then holds that day, its time
    # means nothing.
    sent_on: date | None = None

    @field_serializer(
        "changed_at", "fast_apply_at", "copilot_at", "by_hand_at", "refusal_received_at",
        "acknowledged_at", "interview_at", "exchange_at", "archived_at", "sent_at",
    )  # fmt: skip
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Board(BaseModel):
    in_progress: list[Row]
    waiting: list[Row]
    interviews: list[Row]  # sent, with an interview recorded
    exchanges: list[Row]  # sent, with an exchange recorded and no interview
    sent: list[Row]
    refused: list[Row]  # sent, and the company said no
    dropped: list[Row]
    # sent and archived by the candidate, and old workflow offers without a Notion status
    archived: list[Row]


def _tab_open(application: Application, open_tabs: list[str] | None) -> bool | None:
    if open_tabs is None or application.form_url is None or application.state not in _FILLED_FORM:
        return None
    if application.lock_tab is not None:  # the agent's tab is in no group the extension reports,
        return True  # but the extension locks it and reports it failed once it is gone
    return any(same_form_url(url, application.form_url) for url in open_tabs)


def _group(application: Application) -> str:
    """Archived for a sent one the candidate archived, else the furthest a sent application went,
    interviews then exchanges, else its state."""
    if application.state == _S.SENT and application.archived_at is not None:
        return "archived"
    if application.state == _S.SENT and application.interview_at is not None:
        return "interviews"
    if application.state == _S.SENT and application.exchange_at is not None:
        return "exchanges"
    return application.state


def _dropped(
    application: Application, reasons: list[str], offers: Mapping[int, Offer]
) -> dict[str, Any]:
    """Why a dropped application was, and the one kept for a duplicate; none for any other."""
    if application.state != _S.DROPPED:
        return {}
    if application.duplicate_of_id is None:
        return {"reasons": reasons}
    kept = offers[application.duplicate_of_id]
    of = DuplicateOf(id=application.duplicate_of_id, title=kept.title, company=kept.company)
    return {"reasons": ["duplicate"], "duplicate_of": of}


def _archived(application: Application, why: tuple[list[str], str | None]) -> dict[str, Any]:
    """Why an archived application was, and its note; none for any other."""
    if application.state != _S.SENT or application.archived_at is None:
        return {}
    return {"reasons": why[0], "note": why[1]}


def _cause(
    a: Application,
    closed: bool,
    answers: Sequence[DraftAnswer],
    wait: FillWait | None,
    reading: bool,
) -> Cause | None:
    """The first cause that blocks an application, in the order of the Applications table: its
    drafted answers (answers), a sign-in page or a captcha, an offer or site closed (closed: the
    offer's page), no form, a cap its fill waits behind (wait), a copilot tab that left its
    hosts while an agent worked in it (tab_left), then any other failed stage.
    A stage failure the page does not word names one line: step_failed. reading: the form_reader
    agent runs on it, so no form is not yet a cause."""
    if a.state in ENDED_STATES:
        return None
    if a.by_hand_at is not None:  # no agent runs on it: a form step taken over is no cause
        if closed:
            return Cause(code="closed")
        return Cause(code="step_failed") if a.draft_error else None  # a text not generated
    created = a.state == _S.CREATED
    if a.state == _S.DRAFTED:
        missing = sum(x.status == AnswerStatus.MISSING for x in answers)
        if missing:
            return Cause(code="questions_missing", count=missing)
        flagged = sum(
            sum(i["sentence"] is not None for i in x.judge_issues or [])
            for x in answers
            if x.status == AnswerStatus.PENDING
        )
        if flagged:
            return Cause(code="sentences_flagged", count=flagged)
    reader = a.form_agent_error if created else None  # a failed read again blocks nothing
    # taken over in its tab, no URL is to be pasted (applai.apply.copilot_take_over)
    form = a.form_url_error if a.copilot_taken_over_at is None else None
    signs_in = (reader, a.fill_error, form)
    if a.state in _FORM_READ and any(e in SIGN_IN for e in signs_in):
        return Cause(code="sign_in")
    if reader == "form_agent_captcha":
        return Cause(code="captcha")
    # a reason says what the page showed; a run that reached no browser, or no tab, saw no page
    if closed or (
        created
        and a.form_agent_reason is not None
        and a.form_agent_error not in ("form_agent_chrome", "form_agent_tab")
    ):
        return Cause(code="closed")
    if created and a.form_agent_error == "form_agent_tab":
        return Cause(code="tab_unusable")
    if created and form and form not in WAITING and not reading and a.form_agent_error is None:
        return Cause(code="no_form")
    if wait is not None:
        return Cause(code="cap")
    if a.fill_error == TAB_LEFT:
        return Cause(code="tab_left")
    failed = (
        (created and a.form_agent_error)
        or a.draft_error
        or (a.state in (_S.FORM_CAPTURED, _S.ANSWERS_CHECKED) and (a.fill_error or form))
        or (a.state == _S.FILLED and a.review_error not in (None, REVIEW_STOPPED))
        or (a.state == _S.VALIDATED and a.send_error)
    )
    return Cause(code="step_failed") if failed else None


def board(
    session: Session,
    user_id: int,
    open_tabs: list[str] | None = None,
    running: Mapping[int, str] | None = None,
    blocked: Mapping[int, Blocked] | None = None,
    waiting_on: Mapping[int, FillWait] | None = None,
    sent_statuses: Sequence[str] = (),
) -> Board:
    """The candidate's applications in eight groups, the latest change first in each.

    open_tabs: the URLs of the tabs in the extension's group, none when it has not said lately.
    running: the agent running now on each application, by id (AgentRunner.running).
    blocked: the applications marked blocked, by id (applai.control.supervisor.blocked).
    waiting_on: the cap each waiting fill stands behind, by id (applai.form.fill_queue.waits).
    sent_statuses: the Notion statuses that put an old workflow offer in sent
      (notion.applied_statuses); one without a status is archived, one with any other is a to-do,
      not listed.
    """
    last_change = (
        select(StateChange.application_id, func.max(StateChange.changed_at).label("at"))
        .group_by(StateChange.application_id)
        .subquery()
    )
    sent = became_sent()
    deferred = (
        defer(Offer.description),
        defer(Application.filled_fields),
        defer(Application.unread_fields),
        defer(Application.copilot_fields),
        defer(Application.copilot_saved),
        defer(Application.company_facts),
        defer(Application.review_problems),
        defer(Application.answer_variants),
        defer(Application.rewrite_state),
        defer(Application.checked_files),
        defer(Application.company_contact),
    )
    applications = session.execute(
        select(Application, Offer, last_change.c.at, sent.c.at)
        .options(*deferred)
        .join(Offer, Offer.id == Application.offer_id)
        .outerjoin(last_change, last_change.c.application_id == Application.id)
        .outerjoin(sent, sent.c.application_id == Application.id)
        .where(Application.user_id == user_id)
    ).all()
    offers = {application.id: offer for application, offer, _, _ in applications}
    # A send is terminal: one label at most. A rescued drop, or an archive undone, is followed by
    # any later one: the latest gives the reasons a row shows.
    terminal_labels = session.execute(
        select(Label.application_id, Label.decision, Label.reasons, Label.note)
        .where(
            Label.user_id == user_id,
            Label.level == "application",
            Label.decision.in_(("dropped", "sent", "archived")),
        )
        .order_by(Label.id)
    )
    drop_reasons: dict[int, list[str]] = {}
    archives: dict[int, tuple[list[str], str | None]] = {}
    sent_outside: set[int] = set()
    for application_id, decision, reasons, note in terminal_labels:
        if application_id is None:
            continue
        if decision == "dropped":
            drop_reasons[application_id] = list(reasons or [])
        elif decision == "archived":
            archives[application_id] = (list(reasons or []), note)
        elif _OUTSIDE_APPLAI in (reasons or ()):
            sent_outside.add(application_id)
    answers: dict[int, list[DraftAnswer]] = {}
    for answer in session.scalars(
        select(DraftAnswer)
        .join(Application, Application.id == DraftAnswer.application_id)
        .where(Application.user_id == user_id, Application.state == _S.DRAFTED)
        .where(DraftAnswer.field_index != NO_FIELD)
    ):
        answers.setdefault(answer.application_id, []).append(answer)
    rows = [
        (
            _group(application),
            Row(
                id=application.id,
                offer_id=offer.id,
                url=offer.url,
                title=offer.title,
                company=offer.company,
                state=application.state,
                origin=OfferOrigin(offer.origin),
                changed_at=changed_at or application.created_at,
                form_url=application.form_url,
                form_url_error=application.form_url_error,
                form_agent_error=application.form_agent_error,
                form_agent_reason=application.form_agent_reason,
                lists_without_choices=lists_without_choices(application),
                fill_error=application.fill_error,
                draft_error=application.draft_error,
                review_error=application.review_error,
                send_error=application.send_error,
                offer_closed=offer.closed_at is not None,
                running=(running or {}).get(application.id),
                agent_state=_agent_state(application, (running or {}).get(application.id)),
                waiting_on=(waiting_on or {}).get(application.id),
                blocked=(blocked or {}).get(application.id),
                cause=_cause(
                    application,
                    offer.closed_at is not None,
                    answers.get(application.id, []),
                    (waiting_on or {}).get(application.id),
                    (running or {}).get(application.id) == "form_reader",
                ),
                **_dropped(application, drop_reasons.get(application.id, []), offers),
                **_archived(application, archives.get(application.id, ([], None))),
                tab_open=_tab_open(application, open_tabs),
                contract_type=offer.contract_type,
                logo=offer.logo,
                fast_apply_at=application.fast_apply_at,
                fast_apply_stopped=application.fast_apply_stopped,
                copilot_at=application.copilot_at,
                by_hand_at=application.by_hand_at,
                **_by_hand_texts(application, offer),
                sent_outside=application.id in sent_outside,
                send_authorized=application.send_authorized_at is not None,
                refusal_quote=application.refusal_quote,
                refusal_received_at=application.refusal_received_at,
                acknowledged_at=application.acknowledged_at,
                interview_at=application.interview_at,
                exchange_at=application.exchange_at,
                archived_at=application.archived_at,
                sent_at=sent_at,
            ),
        )
        for application, offer, changed_at, sent_at in applications
    ]
    old_workflow = session.scalars(
        select(Offer)
        .options(defer(Offer.description))
        .where(
            Offer.user_id == user_id,
            Offer.origin == OfferOrigin.OLD_WORKFLOW,
            # a to-do status is read and triaged: it shows on review (watch.details.to_read)
            or_(Offer.notion_status.is_(None), Offer.notion_status.in_(sent_statuses)),
            Offer.id.not_in(select(Application.offer_id)),
        )
    )
    rows += [
        (
            _S.SENT if offer.notion_status in sent_statuses else "archived",
            Row(
                id=None,
                offer_id=offer.id,
                url=offer.url,
                title=offer.title,
                company=offer.company,
                state=offer.notion_status,
                origin=OfferOrigin.OLD_WORKFLOW,
                changed_at=offer.notion_sent_at,
                sent_on=offer.notion_sent_on,
                contract_type=offer.contract_type,
                logo=offer.logo,
            ),
        )
        for offer in old_workflow
    ]

    def group(*states: str) -> list[Row]:
        mine = [row for state, row in rows if state in states]
        return sorted(mine, key=lambda row: (row.changed_at, row.offer_id), reverse=True)

    return Board(
        in_progress=group(*_IN_PROGRESS),
        waiting=group(*_WAITING),
        interviews=group("interviews"),
        exchanges=group("exchanges"),
        sent=group(_S.SENT),
        refused=group(_S.REFUSED),
        dropped=group(_S.DROPPED),
        archived=group("archived"),
    )
