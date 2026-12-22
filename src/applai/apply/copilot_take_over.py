"""The candidate takes over, in its own tab, a form an agent filled (ADR 0023).

POST /api/browser/copilot/{id}/take-over makes the application a copilot one on the tab its lock
is on: the lock lets the candidate's click through (applai.chrome.send_lock), and what they send
is recorded by applai.apply.copilot_send. A reviewed or checked form goes back to filled, where
copilot's stays (ADR 0016); its review, a blocking problem included, and its filled fields are
kept, and fast apply ends (TAKEN_OVER). It sends nothing and authorizes nothing (ADR 0003).

A refusal answers 409 with a French sentence and writes nothing (_refusal). The run locks of the
agents that work on a filled form are held meanwhile, so none starts on it, and the write goes
under the database's write lock: of a takeover and a final validation at the same moment, one
wins. The same post again changes nothing. Afterwards no agent starts on it by itself: the
supervisor skips it (copilot_taken_over_at), until its answers are reopened."""

from contextlib import ExitStack
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, AlreadyRunning
from applai.apply.by_hand import BY_HAND
from applai.apply.copilot import CLICKS, TAB_CLOSED
from applai.chrome.extension import BROWSER_PREFIX, LockedTab, record_extension_version
from applai.database import hold_write_lock
from applai.form.fill_files import letter_language
from applai.form.fill_queue import FORM_FILLER, TO_VALIDATE
from applai.form.review.agent import AGENT as REVIEW
from applai.models import LOCAL_USER_ID, TAKEN_OVER, Application, Offer, stop
from applai.models.base import utc
from applai.orchestrator import Actor, ApplicationState, move
from applai.texts.form_reader import AGENT as FORM_READER

router = APIRouter(prefix=BROWSER_PREFIX, dependencies=[Depends(record_extension_version)])

SENT = "Cette candidature est déjà envoyée."
REFUSED = "L'entreprise a déjà refusé cette candidature."
DROPPED = "Cette candidature est abandonnée."
VALIDATED = "Cette candidature est déjà validée : son envoi se suit dans applAI."
NOT_FILLED = "Le formulaire n'est pas encore rempli : suis la candidature dans applAI."
ELSEWHERE = "Cette candidature se finit dans un autre onglet : continue là-bas."
FILLING_AGAIN = "Un nouveau remplissage est demandé : suis-le dans applAI."
REVIEWING = "La relecture est en cours : réessaie quand elle est finie."
BUSY = "Un agent travaille sur cette candidature : réessaie quand il a fini."
TAB_LOST = (
    "applAI n'a plus l'onglet de ce formulaire, fermé ou déverrouillé : « Reprendre la"
    " candidature » dans applAI le remplit à nouveau."
)
OTHER_TAB = "applAI a rempli ce formulaire dans un autre onglet : reprends la main dans celui-là."


@router.post("/copilot/{application_id}/take-over", status_code=204)
def copilot_take_over(application_id: int, body: LockedTab, request: Request) -> None:
    """Hand the form to the candidate in the tab (this module's docstring)."""
    s = request.app.state
    working = False
    with CLICKS, ExitStack() as locks:  # the same post twice at once: the second changes nothing
        if s.watch is not None:
            runner: AgentRunner = s.watch.runner
            try:
                for agent in (FORM_FILLER, FORM_READER, REVIEW):
                    locks.enter_context(runner.lock(agent, application_id=application_id))
            except AlreadyRunning:
                raise HTTPException(409, BUSY) from None
            working = application_id in runner.running()
        with Session(s.engine) as session, session.begin():
            hold_write_lock(session)
            _take_over(session, application_id, body.tab_id, utc(s.clock()), working)


def _take_over(
    session: Session, application_id: int, tab_id: int, now: datetime, working: bool
) -> None:
    """Take the application over in the caller's transaction, or raise its refusal; working:
    an agent runs on it."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != LOCAL_USER_ID:
        raise HTTPException(404, "no such application")
    if why := _refusal(app, tab_id, working):
        raise HTTPException(409, why)
    if app.copilot_at is not None:
        return  # the same post again, or copilot's own: the candidate sends in this tab already
    if app.state != ApplicationState.FILLED:
        move(session, app, ApplicationState.FILLED, Actor.CANDIDATE)
    app.copilot_language = letter_language(session.get_one(Offer, app.offer_id), app)
    app.copilot_at = app.copilot_taken_over_at = now
    app.copilot_tab_id, app.copilot_photo = tab_id, "auto"
    stop(app, TAKEN_OVER)


def _refusal(app: Application, tab_id: int, working: bool) -> str | None:
    """Why the tab cannot take the application over, the first cause that holds, if any."""
    copilot, state = app.copilot_at is not None, app.state
    reviewed = app.review_problems is not None or app.review_error is not None
    causes = (
        (app.by_hand_at is not None, BY_HAND),
        (state == ApplicationState.SENT, SENT),
        (state == ApplicationState.REFUSED, REFUSED),
        (state == ApplicationState.DROPPED, DROPPED),
        (state == ApplicationState.VALIDATED, VALIDATED),
        (state not in TO_VALIDATE, NOT_FILLED),
        (copilot and app.copilot_tab_id is None, TAB_CLOSED),
        (copilot and app.copilot_tab_id != tab_id, ELSEWHERE),
        (app.fill_again_at is not None, FILLING_AGAIN),
        # A fill never counted is older than migration 0057: no Review of it will come.
        (not copilot and not reviewed and app.fill_count > 0, REVIEWING),
        (not copilot and working, BUSY),
        (not copilot and app.lock_tab is None, TAB_LOST),
        (not copilot and app.lock_tab != tab_id, OTHER_TAB),
    )
    return next((why for holds, why in causes if holds), None)
