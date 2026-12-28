"""The extension's notifications: the good offers just found, each told once, and « Postuler »,
which accepts one as « Intéressé » does. Which offers are listed is applai.offers.notifications's.

These routes are the extension's alone (SameOriginWrites in applai.app); it stays refused on the
decision route, which also declines and records a send. None of them sends or authorizes a send
(ADR 0003): the candidate's click passes the offer gate only.
"""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from applai.api.deps import _MinScore, _Session
from applai.api.offers import look_for_form, record_decision
from applai.apply.copilot_status import untaken
from applai.chrome.extension import BROWSER_PREFIX, record_extension_version
from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.models.base import utc
from applai.offers.earlier import started_title
from applai.offers.notifications import mark_shown, refusal, to_notify
from applai.offers.quota import QuotaError, QuotaFull
from applai.offers.review import Decision, DecisionRequest, EarlierApplication
from applai.settings import SettingsError, notification_min_score
from applai.watch import notion

MAX_SHOWN = 500  # offers marked at once

router = APIRouter(
    prefix=f"{BROWSER_PREFIX}/notifications", dependencies=[Depends(record_extension_version)]
)


class Notification(BaseModel):
    """An offer to notify the candidate of; earlier_application as To review's card shows it,
    started_application the title of one not sent (applai.offers.earlier.started_title)."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    company: str
    score: int
    earlier_application: EarlierApplication | None
    started_application: str | None = None


class Shown(BaseModel):
    model_config = ConfigDict(extra="forbid")
    offer_ids: list[int] = Field(max_length=MAX_SHOWN)


class Accepted(BaseModel):
    """The application, and its offer's page, to open at once unless copilot has a tab for it, the
    candidate applies by hand or it ended (copilot_status.untaken)."""

    application_id: int
    offer_url: str | None


@router.get("")
def notifications(session: _Session, min_score: _MinScore, request: Request) -> list[Notification]:
    """The offers to notify the candidate of, best score first; none in the demo."""
    s = request.app.state
    if s.demo:
        return []
    try:
        least = max(min_score, notification_min_score(s.data_dir))
    except SettingsError as error:
        raise HTTPException(500, str(error)) from None
    statuses = notion.applied_statuses(s.data_dir)
    found = to_notify(session, LOCAL_USER_ID, least, statuses, utc(s.clock()))
    listed = [Notification.model_validate(card) for card in found]
    for offer in listed:
        offer.started_application = started_title(
            session, LOCAL_USER_ID, offer.company, offer.title
        )
    return listed


@router.post("/shown", status_code=204)
def shown(body: Shown, session: _Session, request: Request) -> None:
    """Keep that the extension showed these offers: they are not listed again."""
    mark_shown(session, LOCAL_USER_ID, body.offer_ids, utc(request.app.state.clock()))
    session.commit()


@router.post("/{offer_id}/accept")
def accept(
    offer_id: int, session: _Session, min_score: _MinScore, request: Request, later: BackgroundTasks
) -> Accepted:
    """« Postuler »: accept the offer as « Intéressé » does, or give the application it has already.

    Under the database's write lock, so of two posts, or one and a decision in applAI, the second
    reads what the first recorded. Refused with a code, nothing recorded: offer_unknown (404),
    offer_declined, offer_closed, company_full (409), demo (403)."""
    s = request.app.state
    if s.demo:
        raise HTTPException(403, "demo")
    try:
        with session.begin():
            hold_write_lock(session)
            offer = session.get(Offer, offer_id)
            if offer is None or offer.user_id != LOCAL_USER_ID:
                raise HTTPException(404, "offer_unknown")
            known = session.scalar(select(Application).where(Application.offer_id == offer_id))
            if known is not None:
                page = offer.url if untaken(known) else None
                return Accepted(application_id=known.id, offer_url=page)
            if (why := refusal(offer)) is not None:
                raise HTTPException(409, why)
            interested = DecisionRequest(decision=Decision.INTERESTED)
            _, application_id = record_decision(session, offer_id, interested, min_score, s)
            offer_url = offer.url
    except QuotaFull:
        raise HTTPException(409, "company_full") from None
    except QuotaError as error:
        raise HTTPException(500, str(error)) from None
    assert application_id is not None  # accepting an offer creates its application
    look_for_form(application_id, s, later)
    return Accepted(application_id=application_id, offer_url=offer_url)
