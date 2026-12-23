"""The header's notice of refusals read in a mail (applai.watch.replies), until the candidate marks
each one seen. « Vu » moves no application; a new quote read for it, or its undo, ends the notice
as it stood."""

from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, field_serializer
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import Application, Offer
from applai.orchestrator import ApplicationState

_UNSEEN = (
    Application.refusal_quote.is_not(None),
    Application.refusal_seen_at.is_(None),
    Application.state.in_((ApplicationState.SENT, ApplicationState.REFUSED)),
)


class Unseen(BaseModel):
    id: int
    company: str
    title: str
    state: Literal["sent", "refused"]  # sent: a probable refusal, to confirm
    refusal_received_at: datetime | None
    quote: str
    logo: str | None  # the company's logo file in logos/, as the review cards have it

    @field_serializer("refusal_received_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class SeenRequest(BaseModel):
    received_at: datetime  # the refusal the candidate saw, as the list gave it


def unseen(session: Session, user_id: int) -> list[Unseen]:
    """The refusals not seen yet, newest first."""
    rows = session.execute(
        select(Application, Offer)
        .join(Offer, Offer.id == Application.offer_id)
        .where(Application.user_id == user_id, *_UNSEEN)
        .order_by(Application.refusal_received_at.desc(), Application.id.desc())
    )
    return [
        Unseen(
            id=application.id,
            company=offer.company,
            title=offer.title,
            state=application.state,  # type: ignore[arg-type]
            refusal_received_at=application.refusal_received_at,
            quote=application.refusal_quote or "",
            logo=offer.logo,
        )
        for application, offer in rows
    ]


def mark_seen(
    session: Session, user_id: int, application_id: int, body: SeenRequest, now: datetime
) -> None:
    """Mark the refusal seen, under the write lock, unless the one stored is not the one the
    candidate saw: a newer mail written meanwhile stays unseen. 404 for an unknown application,
    409 for no refusal unseen or another one."""
    saw = body.received_at
    if saw.tzinfo is not None:
        saw = saw.astimezone(UTC).replace(tzinfo=None)
    with session.begin():
        hold_write_lock(session)
        application = session.scalar(
            select(Application).where(
                Application.id == application_id, Application.user_id == user_id
            )
        )
        if application is None:
            raise HTTPException(404, "no such application")
        listed = session.scalar(
            select(Application.id).where(Application.id == application_id, *_UNSEEN)
        )
        if listed is None or application.refusal_received_at != saw:
            raise HTTPException(409, f"Application {application_id} has no such refusal to see.")
        application.refusal_seen_at = now
