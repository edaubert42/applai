"""Copilot started from applAI: the extension is asked for a tab, where copilot fills the form (ADR
0014, 0019, 0028) and the candidate sends it themselves. Two asks:

- ask(), an offer accepted with « Intéressé » (#1045): its application is marked (tab_asked_at)
  when its offer's language, found as copilot's start finds it for an application it takes over
  (letter_language), has a CV source; else it goes the way an accept went before. Fast apply,
  « already applied », by hand and copilot's own click ask for none. Until its tab is posted, no
  form_reader reads it (applai.texts.form_reader.to_read).
- ask_unfinished(), POST /api/applications/{id}/resume (applai.api.apply): the candidate asks for
  the tab of an unfinished application, at any step (resume_asked_at), by hand too. Refused with a
  code, nothing written, when no tab can make it copilot's (copilot_take_over.out_of_reach), when
  the site closed its offer, or without a CV in its language. No state moves and no agent starts
  before the tab, and one by hand stays so.

GET /api/browser/code-fills lists both, once each, none in the demo. An accepted offer is listed
once its form's URL step ended: the form's URL, else the offer's page for a LinkedIn offer with no
link (its Easy Apply); one whose form's URL was not found waits for the candidate's paste. A
resumed application is listed in front, whatever that step gave, with its tab when it has one
(_its_tab), for LISTED after its ask: no tab opens by surprise when Chrome comes back later. It
waits while the form_reader reads its form in a tab of its own, and one by hand while a text of it
is written, which would be lost.

POST /api/browser/code-fills/{id}/tab gives a listed application its tab (open_tab; the route is
applai.api.apply.code_fill_tab, above the pipeline), one opened just before LISTED ended too. It
goes on from its step there as at the click on « Remplir avec applAI » (applai.apply.copilot.go_on)
with code_fill: no form_reader starts before the extension's first read (applai.apply.code_fill),
but in its own tab left with no lock, where a failed reading runs again. One by hand becomes
copilot's first, for good, with its texts and its checked CV (applai.apply.by_hand.hand_over,
by_hand_check.keep_cv).
But its own copilot tab once the candidate took it over there stays theirs, and the tab an agent
filled its form in is taken over (ADR 0023), or left as it is while an agent works on it. Under the
database's write lock, so of two posts one wins; an application not listed: 409, unknown: 404; 503
when the watch is off. It sends nothing and authorizes nothing (ADR 0003).
"""

from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.agents import AgentRunner, AlreadyRunning, locked_subject
from applai.apply.by_hand import hand_over, resumed_language
from applai.apply.by_hand_check import keep_cv
from applai.apply.copilot import NO_CV, UNFILLED, Refused, cv_languages, start_again
from applai.apply.copilot_take_over import filled_in, out_of_reach, take_over
from applai.chrome.extension import BROWSER_PREFIX, record_extension_version
from applai.database import hold_write_lock
from applai.form.fill_files import letter_language
from applai.form.fill_queue import FORM_FILLER, TO_VALIDATE
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.models.base import utc
from applai.orchestrator import ApplicationState
from applai.profile import ProfileError
from applai.texts import form_reader
from applai.texts.capture import LINKEDIN_NO_LINK
from applai.texts.draft.agent import AGENT as DRAFTING

router = APIRouter(prefix=BROWSER_PREFIX, dependencies=[Depends(record_extension_version)])
LISTED = timedelta(minutes=10)  # how long after its ask a resumed application is listed
OFFER_CLOSED = "refused_offer_closed"  # a code, as copilot_take_over's
# The offers just accepted asking for a tab and having none, once their form's URL step ended.
ASKING = and_(
    Application.tab_asked_at.is_not(None),
    Application.copilot_at.is_(None),
    Application.state == ApplicationState.CREATED,
    Application.by_hand_at.is_(None),
    or_(Application.form_url.is_not(None), Application.form_url_error == LINKEDIN_NO_LINK),
)
# What became of the tab posted: the caller has copilot go on there, a new tab or its own; or it is
# taken over from the agents; or nothing changed but the ask, which ended.
type Given = Literal["new_tab", "own_tab", "taken_over", "as_it_was"]


class TabAsked(BaseModel):
    application_id: int
    url: str  # where the tab opens
    front: bool  # the candidate asked for it: it comes to the front
    tab_id: int | None  # its tab, if any: copilot's, else the form_filler's


class TabOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)


def ask(session: Session, application: Application, data_dir: Path, now: datetime) -> None:
    """Mark an application « Intéressé » just accepted as asking for a tab, when its offer's
    language has a CV source, in the caller's session."""
    offer = session.get_one(Offer, application.offer_id)
    if _no_cv(session, application, offer, data_dir) is None:
        application.tab_asked_at = now


def ask_unfinished(
    session: Session, user_id: int, application_id: int, data_dir: Path, now: datetime
) -> None:
    """Keep the candidate's ask for the tab of an unfinished application, in the caller's
    transaction. Raises Refused."""
    app, offer = _known(session, user_id, application_id)
    if why := _refusal(app, offer) or _no_cv(session, app, offer, data_dir):
        raise Refused(409, why)
    app.resume_asked_at = now


@router.get("/code-fills")
def asked(request: Request) -> list[TabAsked]:
    """The applications asking for a tab, oldest first (this module's docstring)."""
    s = request.app.state
    if s.demo:
        return []
    runner = s.watch.runner if s.watch is not None else None
    resumed = Application.resume_asked_at >= utc(s.clock()) - LISTED
    query = (
        select(Application, Offer, resumed, ASKING)
        .join(Offer, Offer.id == Application.offer_id)
        .where(Application.user_id == LOCAL_USER_ID, or_(resumed, ASKING))
        .order_by(Application.id)
    )
    listed: list[TabAsked] = []
    with Session(s.engine) as session:
        for app, offer, recent, accepted in session.execute(query):
            front = bool(recent) and _held_back(runner, app, offer) is None
            if front or accepted:
                url, tab = app.form_url or offer.url, _its_tab(app)
                listed.append(TabAsked(application_id=app.id, url=url, front=front, tab_id=tab))
    return listed


def _its_tab(app: Application) -> int | None:
    """The tab the extension brings back: copilot's, else the last the form_filler worked in.
    Before the form is read, the agents' tab is the form_reader's: never that one. By hand, none:
    hand_over forgets the tab it had, whose lock the extension would wait for to read the form."""
    if app.by_hand_at is not None:
        return None
    if app.copilot_at is not None:
        return app.copilot_tab_id
    return app.lock_tab if app.state != ApplicationState.CREATED else None


def open_tab(
    session: Session, state: State, application_id: int, tab_id: int, now: datetime
) -> tuple[Application, Given]:
    """Give the listed application its tab and end its ask. The session holds the database's write
    lock from here, so a second post reads what the first one gave; it is committed, unless copilot
    goes on: the caller has it do so in that same transaction. Raises Refused, nothing written."""
    runner = state.watch.runner
    app, offer = _known(session, LOCAL_USER_ID, application_id)
    accepted = session.scalar(select(ASKING).where(Application.id == app.id))
    why = _held_back(runner, app, offer)
    if why is None and app.resume_asked_at is None:
        why = f"Application {application_id} asks for no tab."
    if why is not None and not accepted:
        raise Refused(409, why)
    app.resume_asked_at = None
    if app.by_hand_at is not None:
        hand_over(session, app, now)
        keep_cv(session, app, state.data_dir)
    given: Given = "new_tab"
    if app.copilot_tab_id == tab_id:
        if app.copilot_taken_over_at is None or app.state not in UNFILLED:
            return app, "own_tab"
        session.commit()  # the candidate's: nothing starts by itself there (ADR 0026)
        return app, "as_it_was"
    if app.copilot_at is None and app.lock_tab == tab_id:
        given = _in_agents_tab(session, runner, app, tab_id, now)
    if given == "new_tab":
        if app.copilot_taken_over_at is not None:
            start_again(app)
        app.copilot_at, app.copilot_photo = now, app.copilot_photo or "auto"
        app.copilot_language = letter_language(offer, app)
    return app, given


def _in_agents_tab(
    session: Session, runner: AgentRunner, app: Application, tab_id: int, now: datetime
) -> Given:
    """The application's tab is the agents' (lock_tab): taken over there, its fill and Review kept,
    when the form filled last is in it, copilot going on in any other; left as it is while an agent
    works on it. No form_filler starts before this is committed."""
    try:
        lock = runner.lock(FORM_FILLER, application_id=app.id)
    except AlreadyRunning:
        session.commit()
        return "as_it_was"
    with lock:
        given: Given = "as_it_was"
        if app.id not in runner.running():
            if app.state not in TO_VALIDATE or not filled_in(app, tab_id):
                return "new_tab"
            take_over(session, app, tab_id, now)
            given = "taken_over"
        session.commit()
        return given


def _known(session: Session, user_id: int, application_id: int) -> tuple[Application, Offer]:
    """The user's application and its offer, read under the database's write lock."""
    hold_write_lock(session)
    app = session.get(Application, application_id)
    if app is None or app.user_id != user_id:
        raise Refused(404, "no such application")
    return app, session.get_one(Offer, app.offer_id)


def _refusal(app: Application, offer: Offer) -> str | None:
    """The code of why the application cannot be resumed, if any."""
    return out_of_reach(app) or (OFFER_CLOSED if offer.closed_at is not None else None)


def _held_back(runner: AgentRunner | None, app: Application, offer: Offer) -> str | None:
    """Why a resumed application gets no tab now, if any: it cannot be resumed any more, or it waits
    for the end of the form_reader, which reads its form in a tab of its own, or by hand, of the
    run that writes a text of it."""
    why, subject = _refusal(app, offer), locked_subject(application_id=app.id)
    if why is not None or runner is None:
        return why
    if runner.held(form_reader.AGENT, subject) and app.copilot_tab_id is None:
        return f"The form of application {app.id} is being read."
    # a text rejected is drafted again with no lock (applai.api.texts.decide_answer)
    writing = runner.held(DRAFTING, subject) or app.id in runner.running()
    if writing and app.by_hand_at is not None:
        return f"A text of application {app.id} is being written."
    return None


def _no_cv(session: Session, app: Application, offer: Offer, data_dir: Path) -> str | None:
    """The code of a profile with no CV source in the application's language: the one its texts
    were drafted in, else the offer's."""
    try:
        languages = cv_languages(data_dir)
    except ProfileError:  # Drafting records it on the application, as at copilot's start
        return None
    by_hand = app.by_hand_at is not None
    language = resumed_language(session, app) if by_hand else letter_language(offer, app)
    return None if language in languages else NO_CV[language]
