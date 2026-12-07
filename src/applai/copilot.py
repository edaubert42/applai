"""Copilot's start (ADR 0014): the offer the candidate has open, sent by the extension with the
language and photo they chose, becomes an application.

start() finds the offer by its URL (applai.notion.same_offer: a LinkedIn job id, else the same
origin, path and query), or creates it, origin manual, read from the tab's page (a page with no
company is refused: duplicates and the quota need it at once). It refuses the same offer already
sent, by ApplAI or in the old workflow's Notion (applied_statuses), naming it, and a dropped
application: it is over. Another offer of the same company is company_limits.yaml's job
(applai.quota): a full quota is refused. The click then accepts the offer as the candidate's
decision, a label at the offer level, with no triage; an application already in progress is
taken over instead, never duplicated, and keeps its state. Either way it records the click, its
tab and the choices. The caller starts form capture and Drafting, or resumes them.

Drafting calls pass_answers_gate on reaching drafted (a later page's gate too), and the click on
an application already drafted does too: the candidate
checks the answers in their tab, so copilot passes the gate on its own, with no label, and
filling starts. Review does not run after its fill (applai.review_form): it stays filled.
"""

from collections.abc import Collection
from datetime import datetime
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import httpx2
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.correct import close_gate
from applai.details import PageError, describe_offer, read_page
from applai.drafting import AnswerStatus
from applai.models import Application, CvChange, DraftAnswer, Offer, OfferOrigin, StateChange
from applai.notion import same_offer
from applai.orchestrator import Actor, ApplicationState
from applai.quota import check_accept
from applai.review import Decision, DecisionRequest, decide

NO_COMPANY = "ApplAI n'a pas trouvé l'entreprise dans la page de l'offre."
UNREADABLE = "ApplAI n'a pas pu lire l'offre dans la page."


class CopilotRequest(BaseModel):
    """The extension's click: the tab's URL and page, the tab, and the candidate's choices."""

    model_config = ConfigDict(extra="forbid")

    url: str = Field(max_length=2000)
    html: str
    tab_id: int = Field(ge=0)
    language: Literal["fr", "en"]
    photo: Literal["auto", "with", "without"]

    @field_validator("url")
    @classmethod
    def _http(cls, url: str) -> str:
        parts = urlsplit(url.strip())
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("the offer's URL starts with http:// or https://")
        return url.strip()


class Started(BaseModel):
    offer_id: int
    application_id: int


class Duplicate(Exception):
    """The same offer was already sent: the earlier one, its application none for a Notion row."""

    def __init__(self, offer: Offer, application_id: int | None) -> None:
        self.detail: dict[str, Any] = {"duplicate": {
            "offer_id": offer.id, "application_id": application_id,
            "title": offer.title, "company": offer.company}}  # fmt: skip
        super().__init__(f"offer {offer.id} was already sent")


class Refused(Exception):
    """A click that starts nothing, with its French reason; status is the HTTP answer's."""

    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        super().__init__(reason)


def start(
    session: Session,
    user_id: int,
    click: CopilotRequest,
    data_dir: Path,
    http: httpx2.Client,
    applied_statuses: Collection[str],
    now: datetime,
    min_score: int,
) -> tuple[Application, bool]:
    """The application the click starts or takes over, and whether it was just created.

    Writes in the caller's session and does not commit. Raises Duplicate, Refused, and
    applai.quota's QuotaFull and QuotaError, or the orchestrator's TransitionError; then the
    caller rolls back and nothing is kept. Logos are downloaded with http.
    """
    urls = session.execute(select(Offer.id, Offer.url).where(Offer.user_id == user_id))
    ids = [offer_id for offer_id, url in urls if same_offer(url, click.url)]
    same = session.scalars(select(Offer).where(Offer.id.in_(ids)).order_by(Offer.id)).all()
    applications = {a.offer_id: a for a in session.scalars(
        select(Application).where(Application.offer_id.in_(ids)))}  # fmt: skip
    for offer in same:
        application = applications.get(offer.id)
        if application is not None and application.state == ApplicationState.SENT:
            raise Duplicate(offer, application.id)
        notion_sent = offer.notion_status in applied_statuses
        if application is None and offer.origin == OfferOrigin.OLD_WORKFLOW and notion_sent:
            raise Duplicate(offer, None)
    # an offer with an application first, then the exact URL, then the oldest
    offer = min(same, key=lambda o: (o.id not in applications, o.url != click.url), default=None)
    application = applications.get(offer.id) if offer else None
    created = application is None
    if application is not None and application.state == ApplicationState.DROPPED:
        raise Refused(409, f"Candidature abandonnée le {_dropped_on(session, application)}.")
    if application is None:
        if offer is None:
            offer = _new_offer(session, user_id, click, data_dir, http)
        check_accept(session, user_id, offer.id, data_dir, applied_statuses, now)
        decide(session, user_id, offer.id, DecisionRequest(decision=Decision.INTERESTED), min_score)
        application = session.scalars(
            select(Application).where(Application.offer_id == offer.id)
        ).one()
    application.copilot_at, application.copilot_tab_id = now, click.tab_id
    application.copilot_language, application.copilot_photo = click.language, click.photo
    return application, created


def pass_answers_gate(session: Session, application: Application) -> bool:
    """Close a drafted application's answers gate if copilot took it, accepting its pending
    answers and CV changes with no label; a missing answer stays missing, its field left blank
    by Filling, and the judge's warnings are not read. Whether the gate was passed."""
    if application.copilot_at is None:
        return False
    answers = select(DraftAnswer).where(DraftAnswer.application_id == application.id)
    changes = select(CvChange).where(CvChange.application_id == application.id)
    for row in [*session.scalars(answers), *session.scalars(changes)]:
        if row.status == AnswerStatus.PENDING:
            row.status = AnswerStatus.ACCEPTED
    close_gate(session, application, Actor.COPILOT)
    return True


def _new_offer(
    session: Session, user_id: int, click: CopilotRequest, data_dir: Path, http: httpx2.Client
) -> Offer:
    """The offer at the click's URL, origin manual, read from its page and described."""
    page = read_page(click.html)
    if not page.company:
        raise Refused(422, NO_COMPANY)
    offer = Offer(user_id=user_id, url=click.url, title=page.title or click.url,
                  company=page.company, origin=OfferOrigin.MANUAL)  # fmt: skip
    session.add(offer)
    session.flush()
    try:
        describe_offer(session, offer, data_dir, http, html=click.html)
    except PageError:  # no text, or Google's consent page: the caller rolls the offer back
        raise Refused(422, UNREADABLE) from None
    return offer


def _dropped_on(session: Session, application: Application) -> str:
    """The day the application was dropped, as a French date."""
    dropped = session.scalar(
        select(func.max(StateChange.changed_at)).where(
            StateChange.application_id == application.id,
            StateChange.to_state == ApplicationState.DROPPED,
        )
    )
    return (dropped or application.updated_at).strftime("%d/%m/%Y")
