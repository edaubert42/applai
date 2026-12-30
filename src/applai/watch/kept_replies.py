"""The replies of companies read in a mail (applai.watch.replies), each kept with its kind until the
candidate clears it. Marking one seen or clearing it moves no application. A probable refusal
becomes a refusal once its application is refused; what the candidate undoes goes away.

Also the header's notice of refusals, until the candidate marks each one seen. « Vu » moves no
application; a new quote read for it, or its undo, ends the notice as it stood."""

from datetime import UTC, datetime
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, field_serializer
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import Application, CompanyReply, InterviewRound, Offer
from applai.orchestrator import ApplicationState

Kind = Literal["interview", "exchange", "refusal", "probable_refusal"]


class Kept(BaseModel):
    """A reply as the page lists it. Dates are in UTC."""

    id: int
    application_id: int
    company: str
    title: str
    logo: str | None  # the company's logo file in logos/, as the review cards have it
    kind: Kind
    quote: str
    received_at: datetime
    starts_at: datetime | None  # when the interview round it is about starts, as now known
    seen: bool

    @field_serializer("received_at", "starts_at")
    def _utc(self, value: datetime | None) -> str | None:
        return None if value is None else value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class Marked(BaseModel):
    ids: list[int]  # of the replies the candidate saw or cleared, as the list gave them


def refused(session: Session, application_id: int, seen_at: datetime | None = None) -> None:
    """The application is refused: its probable refusals are refusals, seen when the candidate
    says so."""
    probable = (
        CompanyReply.application_id == application_id,
        CompanyReply.kind == "probable_refusal",
    )
    seen = func.coalesce(CompanyReply.seen_at, seen_at)
    session.execute(update(CompanyReply).where(*probable).values(kind="refusal", seen_at=seen))


def forget(session: Session, application_id: int, *kinds: Kind) -> None:
    """Take away the application's replies of these kinds, which the candidate undid."""
    undone = CompanyReply.application_id == application_id, CompanyReply.kind.in_(kinds)
    session.execute(delete(CompanyReply).where(*undone))


def kept(session: Session, user_id: int) -> list[Kept]:
    """The replies not cleared, newest first."""
    seen = CompanyReply.seen_at.is_not(None).label("seen")
    offer = Offer.company, Offer.title, Offer.logo
    said = CompanyReply.kind, CompanyReply.quote, CompanyReply.received_at
    rows = session.execute(
        select(CompanyReply.id, Application.id.label("application_id"), *offer, *said, seen)
        .add_columns(InterviewRound.starts_at)
        .join(Application, Application.id == CompanyReply.application_id)
        .join(Offer, Offer.id == Application.offer_id)
        .outerjoin(InterviewRound, InterviewRound.id == CompanyReply.round_id)
        .where(CompanyReply.user_id == user_id, CompanyReply.cleared_at.is_(None))
        .order_by(CompanyReply.received_at.desc(), CompanyReply.id.desc())
    )
    return [Kept.model_validate(row, from_attributes=True) for row in rows]


def mark(
    session: Session,
    user_id: int,
    ids: list[int],
    column: Literal["seen_at", "cleared_at"],
    now: datetime,
) -> None:
    """Date these replies seen or cleared; an unknown one or another user's changes nothing."""
    mine = CompanyReply.user_id == user_id, CompanyReply.id.in_(ids)
    with session.begin():
        session.execute(update(CompanyReply).where(*mine).values({column: now}))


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
        same = CompanyReply.application_id == application_id, CompanyReply.received_at == saw
        refusals = CompanyReply.kind.in_(("refusal", "probable_refusal"))
        session.execute(update(CompanyReply).where(*same, refusals).values(seen_at=now))
