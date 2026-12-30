"""The replies of companies read in a mail (applai.watch.replies), each kept with its kind until the
candidate clears it. Marking one seen or clearing it moves no application. A probable refusal
becomes a refusal once its application is refused; what the candidate undoes goes away.

Also the header's notice of refusals, until the candidate marks each one seen. « Vu » moves no
application; a new quote read for it, or its undo, ends the notice as it stood."""

from collections.abc import Sequence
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


def keep(  # noqa: PLR0913 - what the mail says
    session: Session,
    application: Application,
    kind: Kind,
    quote: str,
    received_at: datetime,
    round: InterviewRound | None = None,
) -> None:
    """Keep what a mail says of the application, in the transaction that records the mail read: a
    mail read once is kept once."""
    session.add(
        CompanyReply(
            user_id=application.user_id,
            application_id=application.id,
            kind=kind,
            quote=quote,
            received_at=received_at,
            round_id=round.id if round else None,
        )
    )


def refused(session: Session, application_id: int, seen_at: datetime | None = None) -> None:
    """The application is refused: its probable refusals are refusals, seen when the candidate
    says so."""
    session.execute(
        update(CompanyReply)
        .where(
            CompanyReply.application_id == application_id, CompanyReply.kind == "probable_refusal"
        )
        .values(kind="refusal", seen_at=func.coalesce(CompanyReply.seen_at, seen_at))
    )


def forget(session: Session, application_id: int, *kinds: Kind) -> None:
    """Take away the application's replies of these kinds, which the candidate undid."""
    session.execute(
        delete(CompanyReply).where(
            CompanyReply.application_id == application_id, CompanyReply.kind.in_(kinds)
        )
    )


def kept(session: Session, user_id: int) -> list[Kept]:
    """The replies not cleared, newest first."""
    rows = session.execute(
        select(CompanyReply, Offer, InterviewRound.starts_at)
        .join(Application, Application.id == CompanyReply.application_id)
        .join(Offer, Offer.id == Application.offer_id)
        .outerjoin(InterviewRound, InterviewRound.id == CompanyReply.round_id)
        .where(CompanyReply.user_id == user_id, CompanyReply.cleared_at.is_(None))
        .order_by(CompanyReply.received_at.desc(), CompanyReply.id.desc())
    )
    return [
        Kept(
            id=reply.id,
            application_id=reply.application_id,
            company=offer.company,
            title=offer.title,
            logo=offer.logo,
            kind=reply.kind,  # type: ignore[arg-type]
            quote=reply.quote,
            received_at=reply.received_at,
            starts_at=starts_at,
            seen=reply.seen_at is not None,
        )
        for reply, offer, starts_at in rows
    ]


def mark(
    session: Session,
    user_id: int,
    ids: Sequence[int],
    column: Literal["seen_at", "cleared_at"],
    now: datetime,
) -> None:
    """Date these replies seen or cleared, in one write; one dated already, unknown or another
    user's does not change."""
    mine = CompanyReply.user_id == user_id
    undated = getattr(CompanyReply, column).is_(None)
    with session.begin():
        session.execute(
            update(CompanyReply)
            .where(mine, undated, CompanyReply.id.in_(ids))
            .values({column: now})
        )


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
