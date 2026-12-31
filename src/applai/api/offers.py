"""The routes of offers: the list, adding one, its card and the candidate's decision."""

# The helpers the modules share keep their underscore, as in app.py before the split.
# pyright: reportPrivateUsage=false

from urllib.parse import urlsplit

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.api.deps import _company_logos, _MinScore, _Session
from applai.apply import copilot_tab
from applai.chrome.extension import is_connected
from applai.form import validation
from applai.models import LOCAL_USER_ID, Application, Offer, OfferOrigin, OfferState, Triage
from applai.models.base import utc
from applai.offers import reread
from applai.offers.quota import QuotaError, QuotaFull, check_accept, load_limits, quotas
from applai.offers.reread import RereadRefused
from applai.offers.review import (
    Card,
    Counts,
    Decision,
    DecisionRequest,
    OfferNotFound,
    Place,
    View,
    cards,
    counts,
    decide,
    place,
)
from applai.orchestrator import TransitionError
from applai.pipeline.drafting import draft_in_background
from applai.texts import form_reader
from applai.texts.capture import find_form
from applai.watch import glassdoor, notion
from applai.watch.match.offer import offer_at
from applai.watch.scan import Watch

router = APIRouter(prefix="/api")


class OfferSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    url: str
    title: str
    company: str
    state: OfferState


class LabelRecorded(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    offer_id: int
    level: str
    decision: str
    reasons: list[str]
    note: str | None
    correction: bool


@router.get("/offers")
def offers(state: OfferState, session: _Session) -> list[OfferSummary]:
    """The candidate's offers in this state, newest first."""
    rows = session.scalars(
        select(Offer)
        .where(Offer.user_id == LOCAL_USER_ID, Offer.state == state)
        .order_by(Offer.created_at.desc(), Offer.id.desc())
    )
    return [OfferSummary.model_validate(row) for row in rows]


class NewOffer(BaseModel):
    """The URL of an offer the candidate adds by hand: https only, kept as given."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(max_length=2000)

    @field_validator("url")
    @classmethod
    def _https(cls, url: str) -> str:
        parts = urlsplit(url.strip())
        if parts.scheme != "https" or not parts.hostname:
            raise ValueError("the offer's URL starts with https://")
        return url.strip()


class OfferAdded(BaseModel):
    id: int
    url: str
    state: OfferState
    added: bool  # false: the URL was already known, and id is that offer's


@router.post("/offers", status_code=201)
def add_offer(body: NewOffer, session: _Session, response: Response) -> OfferAdded:
    """Add an offer the candidate found elsewhere, new and with origin manual: the next scan
    reads its page (the extension, for its hosts) and triages it. A URL already known (a LinkedIn
    offer in either form) is not added twice: 200, and the answer names the offer it belongs to."""
    offer = offer_at(session, LOCAL_USER_ID, body.url)
    added = offer is None
    if offer is None:
        # The page gives the company; until it is read, the URL is the title.
        offer = Offer(user_id=LOCAL_USER_ID, url=body.url, title=body.url, company="")
        offer.origin = OfferOrigin.MANUAL
        session.add(offer)
        try:
            session.flush()
            # SQLite lets one writer through: the same offer in another form, added at the same
            # time, is seen here.
            rival = offer_at(session, LOCAL_USER_ID, body.url, other_than=offer.id)
        except IntegrityError:  # the same URL added at the same time
            session.rollback()
            rival = offer_at(session, LOCAL_USER_ID, body.url)
        if rival is None:
            session.commit()
        else:
            session.rollback()
            offer, added = session.get_one(Offer, rival.id), False
    if not added:
        response.status_code = 200
    return OfferAdded(id=offer.id, url=offer.url, state=OfferState(offer.state), added=added)


@router.get("/review")
def review(view: View, session: _Session, min_score: _MinScore, request: Request) -> list[Card]:
    """The cards of one view of the To review screen; a re-read ask nobody answered ends first."""
    if reread.expire(session, utc(request.app.state.clock())):
        session.commit()
    s = request.app.state
    statuses = notion.applied_statuses(s.data_dir)
    try:
        limits = load_limits(s.data_dir)
    except QuotaError as error:
        raise HTTPException(status_code=500, detail=str(error)) from None
    found = cards(session, LOCAL_USER_ID, view, min_score, statuses)
    places = quotas(
        session, LOCAL_USER_ID, limits, statuses, utc(s.clock()), [c.company for c in found]
    )
    rated = glassdoor.ratings(session, LOCAL_USER_ID, [c.company for c in found])
    for card in found:
        card.quota = places.get(card.company)
        card.glassdoor = rated.get(card.company)
    _company_logos(request, found)
    return found


@router.get("/review/counts")
def review_counts(session: _Session, min_score: _MinScore) -> Counts:
    """How many offers each view of the To review screen holds: it loads a view's cards only
    when the candidate opens it."""
    return counts(session, LOCAL_USER_ID, min_score)


class OfferPlace(BaseModel):
    place: Place


@router.get("/offers/{offer_id}/place")
def offer_place(offer_id: int, session: _Session, min_score: _MinScore) -> OfferPlace:
    """Where the offer a link asks for stands on the To review screen; records nothing."""
    try:
        return OfferPlace(place=place(session, LOCAL_USER_ID, offer_id, min_score))
    except OfferNotFound:
        raise HTTPException(status_code=404, detail="no such offer") from None


@router.post("/offers/{offer_id}/decision", status_code=201)
def decision(
    offer_id: int,
    body: DecisionRequest,
    session: _Session,
    min_score: _MinScore,
    request: Request,
    later: BackgroundTasks,
) -> LabelRecorded:
    """Record the candidate's decision on an offer as a label, and move the offer.

    An accepted offer's application then gets its form's URL in the background, with the
    watch's HTTP client (texts.capture), then the form_reader agent reads its form, unless the
    URL waits for the extension (texts.form_reader); without the watch, the candidate pastes it.
    « Intéressé » asks the extension for a tab instead, where copilot fills it
    (applai.apply.copilot_tab): no form_reader reads it before that tab's first read.
    A decline as already_applied also records its application sent outside applAI, in the same
    transaction, and writes back to Notion: nothing is looked for or sent (ADR 0003).
    fast_apply accepts the offer and records fast apply on its new application (ADR 0012).
    """
    sends = body.already_applied or body.decision == Decision.FAST_APPLY
    if sends and request.app.state.demo:  # a send recorded, or authorized in advance
        raise HTTPException(403, "Refused: nothing is sent in the demo.")
    s = request.app.state
    try:
        with session.begin():
            recorded, application_id = record_decision(session, offer_id, body, min_score, s)
    except OfferNotFound:
        raise HTTPException(status_code=404, detail="no such offer") from None
    except QuotaFull as full:
        raise HTTPException(status_code=409, detail=full.quota.model_dump(mode="json")) from None
    except QuotaError as error:
        raise HTTPException(status_code=500, detail=str(error)) from None
    except TransitionError as error:
        raise HTTPException(status_code=409, detail=str(error)) from None
    if body.already_applied and application_id is not None:
        later.add_task(validation.write_sent_in_background, s.engine, s.data_dir, application_id)
    if body.accepts and application_id:
        look_for_form(application_id, s, later)
    return recorded


def record_decision(
    session: Session, offer_id: int, body: DecisionRequest, min_score: int, s: State
) -> tuple[LabelRecorded, int | None]:
    """Check the quota, record the decision and what goes with it on the offer's application, in
    the caller's transaction: the label, and the application's id. For the decision route and
    « Postuler » (applai.api.notifications)."""
    if body.accepts:
        statuses = notion.applied_statuses(s.data_dir)
        check_accept(session, LOCAL_USER_ID, offer_id, s.data_dir, statuses, utc(s.clock()))
    label = decide(session, LOCAL_USER_ID, offer_id, body, min_score)
    recorded = LabelRecorded.model_validate(label)
    application = session.scalar(select(Application).where(Application.offer_id == offer_id))
    if application is None:
        return recorded, None
    if body.already_applied:
        validation.mark_sent_outside(session, LOCAL_USER_ID, application.id)
    if body.decision == Decision.FAST_APPLY:
        application.fast_apply_at = utc(s.clock())
    if body.decision == Decision.INTERESTED:
        copilot_tab.ask(session, application, s.data_dir, utc(s.clock()))
    return recorded, application.id


def look_for_form(application_id: int, s: State, later: BackgroundTasks) -> None:
    """Look for an accepted offer's form in the background, with the watch only."""
    watch: Watch | None = s.watch
    if watch is None:
        return
    later.add_task(find_form, s.engine, application_id, watch.http)
    if s.address is not None:  # once found, or not, the form_reader reads it (ADR 0013)
        later.add_task(form_reader.read_in_chrome, s.engine, s.data_dir, watch.runner,
                       application_id, s.address, s.clock, draft_in_background)  # fmt: skip


@router.post("/offers/{offer_id}/reread", status_code=202)
def reread_offer(offer_id: int, session: _Session, min_score: _MinScore, request: Request) -> None:
    """Ask the extension for the page of an offer described from its alert only, once more.

    409 when the offer cannot be read again, one is pending, or the extension is not connected
    (applai.offers.reread); the extension answers within a minute or so, the card shows the result.
    """
    offer = session.scalar(
        select(Offer).where(Offer.id == offer_id, Offer.user_id == LOCAL_USER_ID)
    )
    if offer is None:
        raise HTTPException(404, "no such offer")
    triage = session.scalar(select(Triage).where(Triage.offer_id == offer_id))
    try:
        reread.request(offer, triage, min_score, utc(request.app.state.clock()))
    except RereadRefused as error:
        raise HTTPException(409, str(error)) from None
    if not is_connected(request):
        session.rollback()
        raise HTTPException(409, "The applAI extension is not connected: open Chrome.")
    session.commit()
