"""Copilot started from applAI (#1045): an offer accepted with « Intéressé » asks the extension
for a tab, where copilot fills its form (ADR 0014, 0019) and the candidate sends it themselves.

ask() marks the accepted application (tab_asked_at) when its offer's language, found as copilot's
start finds it for an application it takes over (offer_language), has a CV source; else it goes
the way an accept went before. Fast apply, « already applied », by hand and copilot's own click
ask for none. Until its tab is posted, no form_reader reads it (applai.texts.form_reader.to_read).

GET /api/browser/code-fills lists the applications asking for a tab and having none, once their
form's URL step ended: the form's URL, else the offer's page for a LinkedIn offer with no link
(its Easy Apply). One whose form's URL was not found waits for the candidate's paste. None in the
demo.

POST /api/browser/code-fills/{id}/tab makes a listed application a copilot one on that tab, as a
click on « Remplir avec applAI » does (the offer's language, photo auto) with code_fill: nothing
starts before the extension's first read (applai.apply.code_fill), but its CV tailoring, which
starts at once as at the click (applai.pipeline.cv_tailoring); 503 when the watch is off. Under
the database's write lock, so of two posts one wins; an application not listed: 409, unknown: 404.
"""

from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from applai.apply.copilot import Started, cv_languages
from applai.chrome.extension import BROWSER_PREFIX, record_extension_version
from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.models.base import utc
from applai.orchestrator import ApplicationState
from applai.pipeline import cv_tailoring
from applai.profile import ProfileError
from applai.texts.capture import LINKEDIN_NO_LINK
from applai.texts.cv import Lang, offer_language
from applai.watch.scan import Watch

router = APIRouter(prefix=BROWSER_PREFIX, dependencies=[Depends(record_extension_version)])
# The applications asking for a tab and having none, once their form's URL step ended.
ASKING = (
    Application.user_id == LOCAL_USER_ID,
    Application.tab_asked_at.is_not(None),
    Application.copilot_at.is_(None),
    Application.state == ApplicationState.CREATED,
    Application.by_hand_at.is_(None),
    or_(Application.form_url.is_not(None), Application.form_url_error == LINKEDIN_NO_LINK),
)


class TabAsked(BaseModel):
    application_id: int
    url: str  # where the tab opens


class TabOpened(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tab_id: int = Field(ge=0)


def ask(session: Session, application: Application, data_dir: Path, now: datetime) -> None:
    """Mark an application « Intéressé » just accepted as asking for a tab, when its offer's
    language has a CV source, in the caller's session."""
    try:
        languages = cv_languages(data_dir)
    except ProfileError:  # Drafting records it on the application, as at copilot's start
        languages = ["fr", "en"]
    if _language(session.get_one(Offer, application.offer_id)) in languages:
        application.tab_asked_at = now


@router.get("/code-fills")
def asked(request: Request) -> list[TabAsked]:
    """The applications asking for a tab and having none, oldest first (this module's
    docstring)."""
    s = request.app.state
    if s.demo:
        return []
    query = select(Application.id, Application.form_url, Offer.url).join(
        Offer, Offer.id == Application.offer_id
    )
    with Session(s.engine) as session:
        rows = session.execute(query.where(*ASKING).order_by(Application.id)).all()
    return [TabAsked(application_id=aid, url=form or offer) for aid, form, offer in rows]


@router.post("/code-fills/{application_id}/tab", status_code=202)
def tab_opened(
    application_id: int, body: TabOpened, request: Request, later: BackgroundTasks
) -> Started:
    """Make a listed application a copilot one on the tab the extension opened for it (this
    module's docstring)."""
    s = request.app.state
    if s.demo:
        raise HTTPException(403, "Refused: copilot fills nothing in the demo.")
    watch: Watch | None = s.watch
    if watch is None:
        raise HTTPException(503, "The watch is off: applAI was started without it.")
    tailoring = None
    try:
        with Session(s.engine) as session, session.begin():
            hold_write_lock(session)  # a second post reads the tab the first one gave
            app = session.scalar(
                select(Application).where(Application.id == application_id, *ASKING)
            )
            if app is None:
                known = session.get(Application, application_id)
                if known is None or known.user_id != LOCAL_USER_ID:
                    raise HTTPException(404, "no such application")
                raise HTTPException(409, f"Application {application_id} asks for no tab.")
            app.copilot_at, app.copilot_tab_id = utc(s.clock()), body.tab_id
            app.copilot_language = _language(session.get_one(Offer, app.offer_id))
            app.copilot_photo = "auto"
            tailoring = cv_tailoring.lock_at_click(watch.runner, app)
            started = Started(offer_id=app.offer_id, application_id=app.id)
    except BaseException:  # nothing written, and no background task releases the lock
        if tailoring is not None:
            tailoring.release()
        raise
    if tailoring is not None:
        later.add_task(cv_tailoring.tailor_in_background, s.engine, s.data_dir, watch.runner,
                       started.application_id, tailoring)  # fmt: skip
    return started


def _language(offer: Offer) -> Lang:
    """The offer's language, as copilot's start finds it (applai.apply.copilot)."""
    return offer_language(offer.title, offer.description, ("fr", "en"))
