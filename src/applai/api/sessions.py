"""The offer sites whose session the extension checks in Chrome (applai.chrome.site_sessions).

It asks each minute which ones, and answers with the address each page ended on, or none: a
failure. It never posts the page, a cookie or an account's name: any other field is refused.
"""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from applai.api.browser import MAX_URL
from applai.chrome.extension import BROWSER_PREFIX, record_extension_version
from applai.chrome.site_sessions import SITES
from applai.models.base import utc
from applai.pipeline import scan_reads
from applai.watch import wttj

router = APIRouter(
    prefix=f"{BROWSER_PREFIX}/sessions", dependencies=[Depends(record_extension_version)]
)


class SiteToCheck(BaseModel):
    site: str
    url: str  # a page that needs a session
    sign_in: str  # where it lands without one


class SiteChecked(BaseModel):
    model_config = ConfigDict(extra="forbid")
    site: str
    started: int = Field(ge=0)  # when the check began, in ms by Chrome's clock
    url: str | None = Field(None, max_length=MAX_URL)


@router.get("")
def to_check(request: Request) -> list[SiteToCheck]:
    """The sites to check now; none in the demo."""
    state = request.app.state
    if state.demo:
        return []
    with Session(state.engine) as session:
        scan = scan_reads.last_scan(session)
    sites = state.site_sessions.to_check(scan and scan.id, utc(state.clock()))
    return [SiteToCheck(site=s, url=SITES[s].page, sign_in=SITES[s].sign_in) for s in sites]


@router.post("", status_code=204)
def checked(body: SiteChecked, request: Request) -> None:
    """Keep what a check says, or a LinkedIn page the extension read."""
    if body.site not in SITES:
        raise HTTPException(404, "no such site")
    state = request.app.state
    signed_in = state.site_sessions.answer(body.site, body.started, body.url, utc(state.clock()))
    if signed_in and body.site == wttj.SOURCE:
        scan_reads.end_signed_out(state)
