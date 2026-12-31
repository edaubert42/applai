"""The routes of the watch: scans, company logos, and the replies read in a mail."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy import select

from applai.api.deps import _company_logos, _Scanner, _Session
from applai.models import LOCAL_USER_ID, Scan
from applai.models.base import utc
from applai.pipeline.scanner import ScanRefused, ScanStatus
from applai.watch import kept_replies
from applai.watch.account import linkedin_stop
from applai.watch.page.logos import IMAGE_TYPES, LOGOS_DIR
from applai.watch.scan import SCAN_ERRORS_LOCK

router = APIRouter(prefix="/api")


@router.post("/applications/{application_id}/refusal/seen", status_code=204)
def refusal_seen(
    application_id: int, session: _Session, request: Request, body: kept_replies.SeenRequest
) -> None:
    """« Vu »: take a refusal read in a mail off the header's notice; the application keeps its
    state. 409 when it is not the refusal now stored."""
    kept_replies.mark_seen(
        session, LOCAL_USER_ID, application_id, body, utc(request.app.state.clock())
    )


@router.get("/refusals/unseen")
def unseen_refusals(session: _Session, request: Request) -> list[kept_replies.Unseen]:
    """The refusals read in a mail that the candidate has not marked seen, newest first."""
    refusals = kept_replies.unseen(session, LOCAL_USER_ID)
    _company_logos(request, refusals)
    return refusals


@router.get("/replies")
def replies(session: _Session, request: Request) -> list[kept_replies.Kept]:
    """The replies of companies read in a mail that the candidate has not cleared, newest first."""
    found = kept_replies.kept(session, LOCAL_USER_ID)
    _company_logos(request, found)
    return found


@router.post("/replies/seen", status_code=204)
def replies_seen(session: _Session, request: Request, body: kept_replies.Marked) -> None:
    """Mark these replies seen; no application moves."""
    now = utc(request.app.state.clock())
    kept_replies.mark(session, LOCAL_USER_ID, body.ids, "seen_at", now)


@router.post("/replies/clear", status_code=204)
def clear_replies(session: _Session, request: Request, body: kept_replies.Marked) -> None:
    """Take these replies off the list; no application moves."""
    now = utc(request.app.state.clock())
    kept_replies.mark(session, LOCAL_USER_ID, body.ids, "cleared_at", now)


@router.post("/linkedin/stops/{stop_id}/resume", status_code=204)
def end_linkedin_stop(stop_id: int, session: _Session, request: Request) -> None:
    """« Reprendre »: let applAI use the LinkedIn account again after the stop shown; the next
    scan reads. Changes nothing when that stop is over or unknown."""
    linkedin_stop.end_stop(session, LOCAL_USER_ID, stop_id, utc(request.app.state.clock()))
    with SCAN_ERRORS_LOCK:
        for scan in session.scalars(select(Scan).where(Scan.user_id == LOCAL_USER_ID)):
            scan.errors = linkedin_stop.without_ended(session, LOCAL_USER_ID, scan.errors)
        session.commit()


# The type a logo is served with, by file extension; the first type of an extension wins.
_LOGO_TYPES = {suffix: kind for kind, suffix in reversed(IMAGE_TYPES.items())}


@router.get("/logos/{name}")
def logo(name: str, request: Request) -> FileResponse:
    """A company's logo, a file of the data directory's logos/; any other name is a 404."""
    logos = (request.app.state.data_dir / LOGOS_DIR).resolve()
    try:
        path = (logos / name).resolve()  # a link out of logos/ ends up outside it
        is_logo = path.parent == logos and path.is_file()
    except (OSError, ValueError):
        raise HTTPException(status_code=404, detail="no such logo") from None
    kind = _LOGO_TYPES.get(path.suffix.lower())
    if not is_logo or kind is None:
        raise HTTPException(status_code=404, detail="no such logo")
    return FileResponse(path, media_type=kind)


class ScanStarted(BaseModel):
    scan_id: int


@router.get("/scan")
def scan_status(scanner: _Scanner) -> ScanStatus:
    return scanner.status()


@router.post("/scan", status_code=202)
def start_scan(scanner: _Scanner, force: bool = False) -> ScanStarted:
    """Start a scan by hand: 409 while one runs, 429 too soon after one without errors, unless
    forced."""
    try:
        return ScanStarted(scan_id=scanner.start(force=force))
    except ScanRefused as refused:
        if refused.seconds_left is None:
            raise HTTPException(409, str(refused)) from None
        retry = {"Retry-After": str(refused.seconds_left)}
        raise HTTPException(429, str(refused), headers=retry) from None


@router.post("/scan/stop", status_code=204)
def stop_scan(scanner: _Scanner) -> None:
    """Ask the running scan to stop cleanly after its current item; 409 when none runs."""
    if not scanner.request_stop():
        raise HTTPException(409, "No scan is running.")
