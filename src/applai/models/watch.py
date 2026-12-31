"""The tables of the watch: the mails and pages it has read, the ratings and its scans."""

from datetime import datetime

from sqlalchemy import JSON, ForeignKey, Index, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from applai.models.base import Base, utc_now


class MailRead(Base):
    """A mail the watch has read, so it is never read again: a job alert, or any other mail, a
    reply, checked for a refusal, an acknowledgment, an invitation to an interview or an
    exchange (applai.watch.replies).

    error says why an alert's offers could not be read; none means they were. agent_read says
    whether the mail_reply agent read a reply: false when no sent application named its company
    then; none for the rows from before the column, and for alerts, which count as read.
    """

    __tablename__ = "mails_read"
    __table_args__ = (
        UniqueConstraint("user_id", "message_id"),
        Index("ix_mails_read_user_kind_sender", "user_id", "kind", "sender"),
        Index("ix_mails_read_user_read_at", "user_id", "read_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    message_id: Mapped[str]  # Graph's immutable id of the mail
    kind: Mapped[str] = mapped_column(default="alert", server_default="alert")  # or reply
    sender: Mapped[str]  # the address the mail came from
    received_at: Mapped[datetime]
    error: Mapped[str | None]
    read_at: Mapped[datetime] = mapped_column(default=utc_now)  # or last checked, if agent_read
    agent_read: Mapped[bool | None]


class CompanyReply(Base):
    """A reply of a company read in a mail (applai.watch.kept_replies), on one application, listed
    until the candidate clears it. A second mail adds its own row. No id is given twice, so a page
    still showing one taken away never marks a later one."""

    __tablename__ = "company_replies"
    __table_args__ = (
        Index("ix_company_replies_user_cleared", "user_id", "cleared_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    application_id: Mapped[int] = mapped_column(ForeignKey("applications.id"))
    kind: Mapped[str]  # applai.watch.kept_replies.Kind
    quote: Mapped[str]  # the mail's sentence that says it
    received_at: Mapped[datetime]  # the mail's date
    # The round an interview's mail is about; none when unknown, or once deleted.
    round_id: Mapped[int | None] = mapped_column(
        ForeignKey("interview_rounds.id", ondelete="SET NULL")
    )
    seen_at: Mapped[datetime | None]
    cleared_at: Mapped[datetime | None]


class CompanyRating(Base):
    """A company's Glassdoor rating, kept once per company (applai.watch.glassdoor).

    names are the folded names the company goes by (watch.match.offer.company_names). The rating and
    its page are none when Glassdoor has no such company; due_at is when it is read again.
    """

    __tablename__ = "company_ratings"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    company: Mapped[str]  # as the first offer wrote it
    names: Mapped[list[str]] = mapped_column(JSON)
    rating: Mapped[float | None]
    url: Mapped[str | None]
    read_at: Mapped[datetime]  # the last time it was asked, read or not
    due_at: Mapped[datetime]


class AtsSearch(Base):
    """A Google site: search on an ATS host (applai.watch.ats_search) or an eFinancialCareers
    search, its URL (applai.watch.page.efinancialcareers), and when the extension last read it.
    A search not read yet has no row."""

    __tablename__ = "ats_searches"
    __table_args__ = (UniqueConstraint("user_id", "query"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    query: Mapped[str]
    read_at: Mapped[datetime]


class LinkedInSearch(Base):
    """A search of LinkedIn's public offers page (applai.watch.page.linkedin_search). One not
    asked yet has no row."""

    __tablename__ = "linkedin_searches"
    __table_args__ = (UniqueConstraint("user_id", "query"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    query: Mapped[str]
    asked_at: Mapped[datetime]  # the last request, answered or not
    read_at: Mapped[datetime | None]  # the last one answered with its offers, the account's too
    error: Mapped[str | None]  # the last request's code, kept until the public page answers
    account_error: Mapped[str | None]  # why the account did not answer the last request instead


class LinkedInRequest(Base):
    """One request to a public LinkedIn page, without the candidate's account
    (applai.watch.page.linkedin_search.get_signed_out), for an offer, or without one for a search:
    how often LinkedIn refuses, and after what."""

    __tablename__ = "linkedin_requests"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int | None] = mapped_column(ForeignKey("offers.id"))
    asked_at: Mapped[datetime]
    status: Mapped[int | None]  # HTTP; none when the page did not load


class LinkedInRead(Base):
    """One call to the candidate's LinkedIn MCP server (applai.watch.linkedin), for an offer, or
    without one for a search (applai.watch.account.linkedin_search).

    Counted per UTC day against the daily limits, failed calls included.
    """

    __tablename__ = "linkedin_reads"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    offer_id: Mapped[int | None] = mapped_column(ForeignKey("offers.id"))
    read_at: Mapped[datetime] = mapped_column(index=True)


class LinkedInStop(Base):
    """A warning LinkedIn gave on the candidate's account.

    Its codes are applai.watch.account.linkedin_stop.WARNINGS. While one has no resumed_at,
    nothing uses the account. Two runs warned at once each add theirs; only the candidate's
    « Reprendre » sets resumed_at.
    """

    __tablename__ = "linkedin_stops"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    code: Mapped[str]  # the page words it: message.<code>, settings.hint.<code>
    stopped_at: Mapped[datetime]
    resumed_at: Mapped[datetime | None]


class AlertStop(Base):
    """The candidate's `I stopped this alert`: the source's silence after its alert of
    last_alert_at is no longer shown (applai.control.silence)."""

    __tablename__ = "alert_stops"
    __table_args__ = (UniqueConstraint("user_id", "source", "last_alert_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    source: Mapped[str]
    last_alert_at: Mapped[datetime]


class Scan(Base):
    """One run of the watch (applai.pipeline.scan): the new offers it found and each step's error.

    finished_at stays none while it runs, or if applAI stopped during it. Its times are the
    scan's clock's.
    """

    __tablename__ = "scans"
    __table_args__ = (Index("ix_scans_user_started", "user_id", "started_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int]
    by_hand: Mapped[bool]  # else at a slot of the schedule
    started_at: Mapped[datetime]
    finished_at: Mapped[datetime | None]
    new_offers: Mapped[int] = mapped_column(default=0)
    errors: Mapped[list[str]] = mapped_column(JSON, default=list)  # in plain words
