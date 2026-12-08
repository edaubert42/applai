"""A by-hand application (« À la main »): the candidate adds an offer by its URL to apply to it
themselves, ApplAI only generating its texts.

add() finds the offer by its exact URL, as POST /api/offers does, or adds it, origin manual. An
offer still new is described at once, from its page (applai.details.describe_offer) or from the
text pasted; a page read only by the extension or LinkedIn's reader asks for its text. The offer
is then accepted, no triage, no label, and its application marked by_hand_at, in one transaction.
No agent runs on it: each agent's entry point refuses it or skips it. The candidate applies
outside ApplAI and records the send (applai.validation.mark_sent_outside; ADR 0003).
"""

from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.cv import Lang, offer_language
from applai.cv_tailoring import headline_problem, without_gender_marker
from applai.details import PageError, describe_offer, on_linkedin, read_by_extension
from applai.models import Application, Offer, OfferOrigin, OfferState
from applai.orchestrator import Actor, move

BY_HAND = "Candidature à la main : aucun agent d'ApplAI ne la prépare."
UNREADABLE = (
    "ApplAI n'a pas pu lire la page de l'offre : colle son texte, avec son intitulé et son"
    " entreprise."
)


class Added(BaseModel):
    """The by-hand application, its offer's title and company, the offer's language, and the
    CV's title: the offer's without its gender marker, none when it is no headline."""

    application_id: int
    title: str
    company: str
    language: Lang
    cv_title: str | None


class Unreadable(Exception):
    """The offer's page cannot be read: the candidate pastes its text."""


class Taken(Exception):
    """The offer already has an application: detail names it."""

    def __init__(self, offer: Offer, application: Application) -> None:
        self.detail: dict[str, Any] = {"taken": {
            "offer_id": offer.id, "application_id": application.id, "state": application.state,
            "title": offer.title, "company": offer.company}}  # fmt: skip
        super().__init__(f"offer {offer.id} has application {application.id}")


def add(
    session: Session,
    user_id: int,
    url: str,
    pasted: tuple[str, str, str] | None,
    data_dir: Path,
    http: httpx2.Client | None,
    now: datetime,
) -> Added:
    """Add the by-hand application of the offer at url; pasted: its title, company and text.
    Writes in the caller's session and does not commit. Raises Unreadable, Taken, the
    orchestrator's TransitionError, or IntegrityError when the same URL was added meanwhile;
    then the caller rolls back and nothing is kept. Nothing is written before the page is read."""
    offer = session.scalar(select(Offer).where(Offer.user_id == user_id, Offer.url == url))
    if offer is not None:
        application = session.scalar(select(Application).where(Application.offer_id == offer.id))
        if application is not None:
            raise Taken(offer, application)
    else:
        offer = Offer(user_id=user_id, url=url, title=url, company="", origin=OfferOrigin.MANUAL)
        session.add(offer)
    if offer.state in (None, OfferState.NEW):  # None: not yet inserted, new by default
        if pasted is not None:
            offer.title, offer.company, offer.description = pasted
        elif http is None or on_linkedin(url) or read_by_extension(url):
            raise Unreadable(url)
        else:
            try:
                describe_offer(session, offer, data_dir, http, refuse_sign_in=True)
            except PageError:
                raise Unreadable(url) from None
    move(session, offer, OfferState.ACCEPTED, Actor.CANDIDATE)
    application = session.scalars(select(Application).where(Application.offer_id == offer.id)).one()
    application.by_hand_at = now
    cv_title = without_gender_marker(offer.title)
    return Added(
        application_id=application.id,
        title=offer.title,
        company=offer.company,
        language=offer_language(offer.title, offer.description, ("fr", "en")),  # as Drafting's
        cv_title=None if headline_problem(cv_title, offer.company) else cv_title,
    )
