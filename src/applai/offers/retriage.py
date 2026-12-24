"""Offers triaged before their page's fields were read are triaged again (applai retriage).

Every offer still triaged or later has its page read again over HTTP (details.read_whole, its
ATS's API included) and goes through triage.retriage_offer with that text: it keeps its state and
gets a new card.
A page that says the offer is closed sets it aside instead, with rule `closed` (offers.closed).
The candidate's decisions are never touched: an accepted or declined offer is not read, nor
is an old-workflow offer (read only). An offer whose page only the extension or the LinkedIn
reader reads is skipped, without a request. A page or a run that fails is counted as failed
with its error, and the command goes on with the next offer. So is one whose ATS's API failed
and whose page's text is shorter than the stored one, which is kept.

applai retriage --short-text does the same for the offers whose stored text is under SHORT_TEXT
characters, and triages again only those whose text got longer.

applai retriage --missing-contract triages again, from its stored text and with no page read,
each of these offers whose contract is empty, LinkedIn's included, so Triage reads the
contract from the text (retriage_missing_contracts). Run again, it leaves alone an offer that
has a contract now.

applai retriage --new-card triages again the same way each of these offers with a text whose
card is older than triage.CARD_VERSION (retriage_new_cards). Run again, or while another run
goes on, it leaves alone an offer on the new card: skipped when it already is, refused when
another run gave it the new card while Triage read it.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime

import httpx2
from sqlalchemy import ColumnElement, Engine, and_, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.database import database_path
from applai.models import LOCAL_USER_ID, AgentRun, Offer, OfferOrigin, OfferState, Triage
from applai.offers.closed import set_closed
from applai.offers.triage import CARD_VERSION, retriage_offer
from applai.profile import Profile
from applai.watch.details import (
    PageError,
    on_linkedin,
    read_by_extension,
    read_whole,
    record_read,
)
from applai.watch.notion import applied_statuses

SHORT_TEXT = 1000  # characters: a stored text under it may not be the whole ad


@dataclass
class Retriaging:
    retriaged: int = 0
    skipped: int = 0
    failed: int = 0
    closed: int = 0  # set aside, not triaged again: the page says the offer is closed
    cost_usd: float = 0.0  # of the new runs, estimated
    errors: list[str] = field(default_factory=list[str])  # "offer <id>: error", one per failure


def retriage_offers(
    engine: Engine,
    http: httpx2.Client,
    runner: AgentRunner,
    profile: Profile,
    short_only: bool = False,
) -> Retriaging:
    """Read again the page of every triaged or later offer and triage it again; short_only:
    only of those with a short text, triaged again when it got longer."""
    retriaging = Retriaging()
    short = func.coalesce(func.length(Offer.description), 0) < SHORT_TEXT
    for offer_id, url in _retriageable(engine, *([short] if short_only else [])):
        if on_linkedin(url) or read_by_extension(url):
            retriaging.skipped += 1
            continue
        try:
            _, page, api_error = read_whole(http, url)
            with Session(engine) as session, session.begin():
                offer = session.get_one(Offer, offer_id)
                record_read(offer, api_error)
                gain = len(page.description) - len(offer.description or "")
            if page.closed:  # set aside, not triaged again
                _close(engine, offer_id)
                retriaging.closed += 1
                continue
            if api_error and (gain < 0 or (short_only and gain == 0)):
                raise PageError(api_error)  # the stored text may be the API's: it stays
            if short_only and gain <= 0:
                retriaging.skipped += 1
                continue
            triage = retriage_offer(
                runner, engine, offer_id, page.description, profile, longer=short_only
            )
        except Exception as error:  # one offer's failure never stops the others
            _failed(retriaging, offer_id, error)
            continue
        _done(engine, retriaging, triage)
    return retriaging


def _close(engine: Engine, offer_id: int) -> None:
    with Session(engine) as session:
        set_closed(
            session, session.get_one(Offer, offer_id), datetime.now(UTC).replace(tzinfo=None)
        )
        session.commit()


def retriage_missing_contracts(engine: Engine, runner: AgentRunner, profile: Profile) -> Retriaging:
    """Triage again, from its stored text, every triaged or later offer with no contract."""
    retriaging = Retriaging()
    missing = (Offer.contract.is_(None), Offer.description.is_not(None))
    for offer_id, _ in _retriageable(engine, *missing):
        try:
            triage = retriage_offer(runner, engine, offer_id, None, profile)
        except Exception as error:  # one offer's failure never stops the others
            _failed(retriaging, offer_id, error)
            continue
        _done(engine, retriaging, triage)
    return retriaging


def retriage_new_cards(engine: Engine, runner: AgentRunner, profile: Profile) -> Retriaging:
    """Triage again, from its stored text, every triaged or later offer on an old card."""
    retriaging = Retriaging()
    old = Offer.id.in_(select(Triage.offer_id).where(Triage.card_version < CARD_VERSION))
    for offer_id, _ in _retriageable(engine, old, Offer.description.is_not(None)):
        if _on_new_card(engine, offer_id):  # another run gave it the new card since
            retriaging.skipped += 1
            continue
        try:
            triage = retriage_offer(runner, engine, offer_id, None, profile, new_card=True)
        except Exception as error:  # one offer's failure never stops the others
            _failed(retriaging, offer_id, error)
            continue
        _done(engine, retriaging, triage)
    return retriaging


def _on_new_card(engine: Engine, offer_id: int) -> bool:
    with Session(engine) as session:
        version = session.scalar(select(Triage.card_version).where(Triage.offer_id == offer_id))
        return version is not None and version >= CARD_VERSION


def _retriageable(engine: Engine, *where: ColumnElement[bool]) -> list[tuple[int, str]]:
    """The id and URL of the triaged or later offers by id, except the old workflow's sent ones."""
    sent = applied_statuses(database_path().parent)
    with Session(engine) as session:
        return [
            (offer.id, offer.url)
            for offer in session.scalars(
                select(Offer)
                .where(
                    Offer.user_id == LOCAL_USER_ID,
                    Offer.state.in_([OfferState.TRIAGED, OfferState.LATER]),
                    ~and_(Offer.origin == OfferOrigin.OLD_WORKFLOW, Offer.notion_status.in_(sent)),
                    *where,
                )
                .order_by(Offer.id)
            )
        ]


def _failed(retriaging: Retriaging, offer_id: int, error: Exception) -> None:
    retriaging.failed += 1
    retriaging.errors.append(f"offer {offer_id}: {error}")


def _done(engine: Engine, retriaging: Retriaging, triage: Triage) -> None:
    retriaging.retriaged += 1
    with Session(engine) as session:
        retriaging.cost_usd += session.get_one(AgentRun, triage.agent_run_id).cost_usd or 0.0
