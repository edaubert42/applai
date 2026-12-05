"""The Applications dashboard: every application, grouped by where it stands.

An application is in progress while its next move is an agent's, waiting while its next
move is the candidate's (a gate), then sent or dropped. An offer the old workflow handles
has no application: the Notion sync only reads it (ADR 0006). It is a row of its own, in
progress, with its Notion status as written; no status is guessed to mean sent or dropped.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, field_serializer
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.cv import offer_contract_type
from applai.models import Application, Label, Offer, OfferOrigin, StateChange
from applai.orchestrator import ApplicationState

_S = ApplicationState

# The states whose next move is the candidate's wait for them (orchestrator's transitions).
_WAITING = (_S.DRAFTED, _S.REVIEWED, _S.FORM_CHECKED, _S.VALIDATED)
_IN_PROGRESS = (_S.CREATED, _S.FORM_CAPTURED, _S.ANSWERS_CHECKED, _S.FILLED)
# The states with a filled form in a tab, waiting for the candidate's last click.
_FILLED_FORM = (_S.FILLED, _S.REVIEWED, _S.FORM_CHECKED, _S.VALIDATED)
# The states of a filled form waiting for final validation: it caps the filling agents.
TO_VALIDATE = (_S.FILLED, _S.REVIEWED, _S.FORM_CHECKED)
FORM_FILLER = "form_filler"  # the agent that fills in Chrome (applai.form_filler)
AgentState = Literal["waiting", "running", "to_validate"]


def fill_agent_waiting(application: Application) -> bool:
    """Whether the form_filler agent is to fill the application: read in Chrome, planned, and
    no failure since; answers_checked, or filled once and asked to fill again (_FILLED_FORM)."""
    return (
        (
            application.state == _S.ANSWERS_CHECKED
            or (application.state in _FILLED_FORM and application.fill_again_at is not None)
        )
        and application.read_in_chrome_at is not None
        and application.fill_plan is not None
        and application.fill_error is None
    )


def _agent_state(application: Application, running: str | None) -> AgentState | None:
    """Where the form_filler agent stands on an application whose form was read in Chrome."""
    if fill_agent_waiting(application):
        return "running" if running == FORM_FILLER else "waiting"
    if application.read_in_chrome_at is not None and application.state in TO_VALIDATE:
        return "to_validate"
    return None


class FillWait(BaseModel):
    """The cap a waiting fill stands behind: its setting, how many fill its room, its maximum."""

    cap: Literal["filling_agents_max", "final_validation_max"]
    count: int
    max: int


class Blocked(BaseModel):
    """A failed stage the supervisor marked blocked (applai.supervisor): the error, and the
    candidate's step, a code the page words (retry, paste_form_url, sign_in, check_extension,
    send_by_hand, check_offer, correct_answers)."""

    stage: str
    error: str
    step: str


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
    form_url: str | None = None  # where its form lives, or why not (applai.capture)
    form_url_error: str | None = None
    form_agent_error: str | None = None  # why the agent reading it in Chrome failed
    form_agent_reason: str | None = None  # what that agent saw on the page, in its own sentence
    fill_error: str | None = None  # why Filling failed: the plan, or the extension (applai.browser)
    draft_error: str | None = None  # why Drafting failed (applai.drafting)
    review_error: str | None = None  # why Review failed (applai.review_form)
    send_error: str | None = None  # why the extension could not send it (applai.browser)
    offer_closed: bool = False  # the site closed the offer after it was accepted (applai.closed)
    running: str | None = None  # the agent running on it now (AgentRunner.running)
    agent_state: AgentState | None = None  # the form_filler agent's, read in Chrome only
    waiting_on: FillWait | None = None  # the cap its waiting fill stands behind (applai.browser)
    blocked: Blocked | None = None  # marked blocked by the supervisor, its error still there
    reasons: list[str] = []  # why the candidate dropped it (applai.validation)
    # Whether the filled form's tab is open; none: not asked, or the extension has not said lately.
    tab_open: bool | None = None
    # permanent, fixed_term, internship or apprenticeship, as the review cards have it
    contract_type: str | None = None
    logo: str | None = None  # the company's logo file in logos/, as the review cards have it
    # Fast apply (ADR 0012): when it was turned on, in UTC, and the code of what stopped it.
    fast_apply_at: datetime | None = None
    fast_apply_stopped: str | None = None
    # A send authorized and not yet done or failed: validated with it, the send is queued.
    send_authorized: bool = False

    @field_serializer("changed_at", "fast_apply_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Board(BaseModel):
    in_progress: list[Row]
    waiting: list[Row]
    sent: list[Row]
    dropped: list[Row]


def _form_key(url: str) -> tuple[str, str, int | None, str, str]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or {"http": 80, "https": 443}.get(scheme)
    return (scheme, (parts.hostname or "").lower(), port, parts.path.rstrip("/"), parts.query)


def same_form_url(a: str, b: str) -> bool:
    """Whether two URLs are the same form: same origin, path and query, as the extension's
    sendForms (extension/background.js) matches a tab; host case and default port do not matter."""
    try:
        return _form_key(a) == _form_key(b)
    except ValueError:
        return a == b


def _tab_open(application: Application, open_tabs: list[str] | None) -> bool | None:
    if open_tabs is None or application.form_url is None or application.state not in _FILLED_FORM:
        return None
    if application.lock_tab is not None:  # the agent's tab is in no group the extension reports,
        return True  # but the extension locks it and reports it failed once it is gone
    return any(same_form_url(url, application.form_url) for url in open_tabs)


def board(
    session: Session,
    user_id: int,
    open_tabs: list[str] | None = None,
    running: Mapping[int, str] | None = None,
    blocked: Mapping[int, Blocked] | None = None,
    waiting_on: Mapping[int, FillWait] | None = None,
) -> Board:
    """The candidate's applications in four groups, the latest change first in each.

    open_tabs: the URLs of the tabs in the extension's group, none when it has not said lately.
    running: the agent running now on each application, by id (AgentRunner.running).
    blocked: the applications marked blocked, by id (applai.supervisor.blocked).
    waiting_on: the cap each waiting fill stands behind, by id (applai.browser.fill_waits).
    """
    last_change = (
        select(StateChange.application_id, func.max(StateChange.changed_at).label("at"))
        .group_by(StateChange.application_id)
        .subquery()
    )
    applications = session.execute(
        select(Application, Offer, last_change.c.at)
        .join(Offer, Offer.id == Application.offer_id)
        .outerjoin(last_change, last_change.c.application_id == Application.id)
        .where(Application.user_id == user_id)
    )
    # A drop is terminal: an application has at most one drop label.
    drops = session.execute(
        select(Label.application_id, Label.reasons).where(
            Label.user_id == user_id, Label.level == "application", Label.decision == "dropped"
        )
    )
    drop_reasons = {application_id: reasons for application_id, reasons in drops}
    rows = [
        (
            str(application.state),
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
                fill_error=application.fill_error,
                draft_error=application.draft_error,
                review_error=application.review_error,
                send_error=application.send_error,
                offer_closed=offer.closed_at is not None,
                running=(running or {}).get(application.id),
                agent_state=_agent_state(application, (running or {}).get(application.id)),
                waiting_on=(waiting_on or {}).get(application.id),
                blocked=(blocked or {}).get(application.id),
                reasons=drop_reasons.get(application.id, []),
                tab_open=_tab_open(application, open_tabs),
                contract_type=offer_contract_type(offer.title, offer.contract),
                logo=offer.logo,
                fast_apply_at=application.fast_apply_at,
                fast_apply_stopped=application.fast_apply_stopped,
                send_authorized=application.send_authorized_at is not None,
            ),
        )
        for application, offer, changed_at in applications
    ]
    old_workflow = session.scalars(
        select(Offer).where(
            Offer.user_id == user_id,
            Offer.origin == OfferOrigin.OLD_WORKFLOW,
            Offer.id.not_in(select(Application.offer_id)),
        )
    )
    rows += [
        (
            _S.CREATED,  # in progress: the old workflow is still handling it
            Row(
                id=None,
                offer_id=offer.id,
                url=offer.url,
                title=offer.title,
                company=offer.company,
                state=offer.notion_status,
                origin=OfferOrigin.OLD_WORKFLOW,
                changed_at=offer.updated_at,
                contract_type=offer_contract_type(offer.title, offer.contract),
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
        sent=group(_S.SENT),
        dropped=group(_S.DROPPED),
    )
