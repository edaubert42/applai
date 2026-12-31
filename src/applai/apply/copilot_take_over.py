"""The candidate takes over, at any moment, a tab an agent drives (ADR 0023, 0026).

POST /api/browser/copilot/{id}/take-over ends the agents' runs on the application, waits for them
to be over, then makes it a copilot one on that tab: the lock lets the candidate's clicks through
(applai.chrome.send_lock), and what they send is recorded by applai.apply.copilot_send. The tab is
copilot's, the one the application's lock is on, or the one its form was last read in (read_tab).

What the agents did is kept: the state stays, but a reviewed or checked form goes back to filled,
where copilot's stays (ADR 0016), with its review and its filled fields; in a tab the form filled
last is not in (it was read again there, or a fill again began), back to drafted, its fill
forgotten: a send has nothing to be compared with. The errors of the runs ended are cleared (why a
form has no URL is none of them), a Review ended is REVIEW_STOPPED, and fast apply ends
(TAKEN_OVER). It sends nothing and authorizes nothing (ADR 0003).

A refusal answers 409 with a code and writes nothing (_refusal), no run ended. A run
that is not over WITHIN_S later is one too: nothing is freed, and the next post goes on from there.
No agent starts on the application meanwhile, and the write goes under the database's write lock:
a takeover or a final validation wins, never both. The same post again changes nothing. No agent
starts on it by itself afterwards, nor does its answers gate close (applai.texts.correct), until its
answers are reopened or, below filled, a new click on the offer (applai.apply.copilot.start); one
filled, the candidate may have filled or reviewed again. The check for a company contact, ended as
any run, starts again (applai.offers.company_contact).
"""

from contextlib import nullcontext
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from applai.agents import FailureKind, StillRunning
from applai.apply.by_hand import BY_HAND
from applai.apply.copilot import CLICKS, TAB_CLOSED
from applai.apply.copilot import VALIDATED as VALIDATED  # one of this route's codes, re-exported
from applai.chrome.extension import BROWSER_PREFIX, LockedTab, record_extension_version
from applai.chrome.send_lock import assign_tab
from applai.database import hold_write_lock
from applai.form.fill_files import letter_language
from applai.form.fill_queue import TO_VALIDATE
from applai.models import (
    LOCAL_USER_ID,
    REVIEW_STOPPED,
    TAKEN_OVER,
    Application,
    Offer,
    forget_fill,
    stop,
)
from applai.models.base import utc
from applai.offers import company_contact
from applai.orchestrator import Actor, ApplicationState, move

router = APIRouter(prefix=BROWSER_PREFIX, dependencies=[Depends(record_extension_version)])

WITHIN_S = 10.0  # how long the runs have to end
SENT = "refused_sent"  # the codes the extension words (extension/locales)
REFUSED = "refused_by_company"
DROPPED = "refused_dropped"
ELSEWHERE = "refused_elsewhere"
STILL_WORKING = "refused_still_working"
TAB_LOST = "refused_tab_lost"
TAB_GONE = "refused_tab_gone"
OTHER_TAB = "refused_other_tab"


@router.post("/copilot/{application_id}/take-over", status_code=204)
def copilot_take_over(application_id: int, body: LockedTab, request: Request) -> None:
    """End the agents' runs and hand the tab to the candidate (this module's docstring)."""
    s = request.app.state
    with Session(s.engine) as session:
        app = _to_take(session, application_id, body.tab_id)
        filled = app.state == ApplicationState.FILLED and app.fill_again_at is None
        if app.copilot_at is not None and (filled or _taken(app)):
            return  # the same post again, or copilot's own: the candidate sends in this tab already
    runner = s.watch.runner if s.watch is not None else None
    try:
        with (
            runner.ended(application_id, WITHIN_S) if runner else nullcontext(),
            CLICKS,
            Session(s.engine) as session,
            session.begin(),
        ):
            hold_write_lock(session)
            app = _to_take(session, application_id, body.tab_id)
            if not _taken(app):  # by the same post, sent twice at once
                take_over(session, app, body.tab_id, utc(s.clock()))
    except StillRunning:
        raise HTTPException(409, STILL_WORKING) from None
    s.copilot_group_tabs.pop(application_id, None)
    if s.watch is not None:
        company_contact.start(s.engine, s.data_dir, s.watch, application_id, s.clock)


def _to_take(session: Session, application_id: int, tab_id: int) -> Application:
    """The application, which the tab may take over, or its refusal raised."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if why := _refusal(app, tab_id):
        raise HTTPException(409, why)
    return app


def _taken(app: Application) -> bool:
    """Whether it is taken over, and no fill asked since."""
    return app.copilot_taken_over_at is not None and app.fill_again_at is None


def take_over(session: Session, app: Application, tab_id: int, now: datetime) -> None:
    """Take the application over in the caller's transaction, no agent left on it."""
    stop(app, TAKEN_OVER)
    app.resume_asked_at = None
    if app.state in TO_VALIDATE and not filled_in(app, tab_id):
        move(session, app, ApplicationState.DRAFTED, Actor.CANDIDATE)
        forget_fill(app)
    elif app.state in TO_VALIDATE and app.state != ApplicationState.FILLED:
        move(session, app, ApplicationState.FILLED, Actor.CANDIDATE)
    if app.state == ApplicationState.FILLED and app.fill_count and app.review_problems is None:
        app.review_error = REVIEW_STOPPED if _ended(app.review_error) else app.review_error
    app.fill_again_at = app.fill_error = app.fill_failed_at = app.draft_error = None
    app.form_agent_error = app.form_agent_reason = None
    if app.form_url is not None:  # else it says the URL step ended: a new click has the form read
        app.form_url_error = None
    app.cv_error = None if _ended(app.cv_error) else app.cv_error
    app.copilot_language = app.copilot_language or letter_language(
        session.get_one(Offer, app.offer_id), app
    )
    app.copilot_at, app.copilot_photo = app.copilot_at or now, app.copilot_photo or "auto"
    app.copilot_tab_id, app.copilot_taken_over_at = tab_id, now
    assign_tab(app, tab_id)


def filled_in(app: Application, tab_id: int) -> bool:
    """Whether the form filled last is in the tab: in copilot's, unless a fill again was asked,
    which may have begun there; else in the one locked before that ask, its own opens after."""
    asked, locked = app.fill_again_at, app.lock_set_at
    if app.copilot_at is not None:
        return asked is None
    return app.lock_tab == tab_id and (asked is None or (locked is not None and locked <= asked))


def _ended(error: str | None) -> bool:
    """Whether a stage's error only says that the takeover ended it, or that it has not begun."""
    return error is None or error.endswith(f": {FailureKind.STOPPED}")


def out_of_reach(app: Application) -> str | None:
    """Why no tab can make the application copilot's, the first cause that holds, if any. By hand is
    none: its candidate may resume it (applai.apply.copilot_tab)."""
    state = app.state
    causes = (
        (state == ApplicationState.SENT, SENT),
        (state == ApplicationState.REFUSED, REFUSED),
        (state == ApplicationState.DROPPED, DROPPED),
        (state == ApplicationState.VALIDATED, VALIDATED),
    )
    return next((why for holds, why in causes if holds), None)


def _refusal(app: Application, tab_id: int) -> str | None:
    """Why the tab cannot take the application over, the first cause that holds, if any."""
    copilot = app.copilot_at is not None
    unlocked = not copilot and tab_id not in (app.lock_tab, app.read_tab)
    if app.by_hand_at is not None:
        return BY_HAND
    causes = (
        (copilot and app.copilot_tab_id is None, TAB_CLOSED),
        (copilot and app.copilot_tab_id != tab_id, ELSEWHERE),
        (unlocked and app.lock_tab is not None, OTHER_TAB),
        (unlocked, TAB_LOST if app.state in TO_VALIDATE else TAB_GONE),
    )
    return out_of_reach(app) or next((why for holds, why in causes if holds), None)
