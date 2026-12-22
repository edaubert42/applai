"""The applications a company accepts per candidate: company_limits.yaml, and how many are used.

company_limits.yaml, in the data directory, is optional (no file: no limit):

    - company: Norvane
      max: 3        # applications the company accepts ...
      days: 90      # ... over this many days

Used is the applications at the company, its name folded as applai.watch.match.offer.company_names
does, over the last days: applAI applications sent (the date they became sent) or accepted and not
yet sent (the acceptance date), and old workflow offers with an applied status (updated_at).
Dropped applications do not count. An invalid file is a QuotaError naming it, never a value.
"""

import os
from collections.abc import Collection
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError
from sqlalchemy import Subquery, func, select
from sqlalchemy.orm import Session

from applai.models import Application, Offer, OfferOrigin, StateChange
from applai.orchestrator import SENT_STATES, ApplicationState
from applai.profile import DATA_DIR_VARIABLE
from applai.watch.match.offer import company_names

LIMITS_FILE = "company_limits.yaml"


class QuotaError(Exception):
    """A company_limits.yaml applAI cannot use. The message never quotes the file's values."""


class Limit(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    company: Annotated[str, Field(min_length=1)]
    max: Annotated[int, Field(ge=1, strict=True)]
    days: Annotated[int, Field(ge=1, strict=True)]


class Quota(BaseModel):
    """A limited company's places as a card shows them; next_free is set when none is left."""

    company: str
    used: int
    max: int
    days: int
    next_free: date | None = None


class QuotaFull(Exception):
    """Accepting an offer of a company whose quota is used."""

    def __init__(self, quota: Quota) -> None:
        self.quota = quota
        super().__init__(f"{LIMITS_FILE}: {quota.company}: {quota.used}/{quota.max} used")


def load_limits(data_dir: Path | str | None = None) -> list[Limit]:
    """The limits of company_limits.yaml in data_dir (by default APPLAI_DATA_DIR's), if any."""
    if data_dir is None:
        data_dir = os.environ.get(DATA_DIR_VARIABLE)
        if not data_dir:
            raise QuotaError(f"{DATA_DIR_VARIABLE} is not set")
    path = Path(data_dir) / LIMITS_FILE
    try:
        content = yaml.safe_load(path.read_bytes())
    except FileNotFoundError:
        return []
    except OSError as error:
        raise QuotaError(f"{LIMITS_FILE}: cannot be read ({error.strerror})") from None
    except yaml.YAMLError:
        raise QuotaError(f"{LIMITS_FILE}: not valid YAML") from None
    if content is None:
        return []
    try:
        return TypeAdapter(list[Limit]).validate_python(content)
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in detail['loc']) or 'the file'}: {detail['msg']}"
            for detail in error.errors()
        ]
    # Outside the except clause, so the ValidationError, which quotes values, is not chained.
    raise QuotaError("\n  ".join([f"{LIMITS_FILE}: refused", *problems]))


def quotas(
    session: Session,
    user_id: int,
    limits: Collection[Limit],
    applied_statuses: Collection[str],
    now: datetime,
    companies: Collection[str],
) -> dict[str, Quota]:
    """The quota of each company of companies that has a limit, by the name it is given as.

    now is naive UTC, as the database's times. The next free place is when the count drops
    below the maximum: the (used - max + 1)th oldest application leaves the window.
    """
    found: dict[str, Quota] = {}
    if not limits:
        return found
    dates = _application_dates(session, user_id, applied_statuses)
    for company in companies:
        names = company_names(company)
        limit = next((lim for lim in limits if names & company_names(lim.company)), None)
        if limit is None:
            continue
        since = now - timedelta(days=limit.days)
        counted = sorted(
            when
            for offer_company, when in dates
            if when > since and company_names(offer_company) & company_names(limit.company)
        )
        full = len(counted) >= limit.max
        found[company] = Quota(
            company=limit.company,
            used=len(counted),
            max=limit.max,
            days=limit.days,
            next_free=(
                (counted[len(counted) - limit.max] + timedelta(days=limit.days)).date()
                if full
                else None
            ),
        )
    return found


def check_accept(
    session: Session,
    user_id: int,
    offer_id: int,
    data_dir: Path | str,
    applied_statuses: Collection[str],
    now: datetime,
) -> None:
    """Raise QuotaFull when the offer's company has no place left, QuotaError on a bad file."""
    company = session.scalar(
        select(Offer.company).where(Offer.id == offer_id, Offer.user_id == user_id)
    )
    if company is not None:
        check_company(session, user_id, company, data_dir, applied_statuses, now)


def check_company(
    session: Session,
    user_id: int,
    company: str,
    data_dir: Path | str,
    applied_statuses: Collection[str],
    now: datetime,
) -> None:
    """Raise QuotaFull when the company has no place left, QuotaError on a bad file."""
    limits = load_limits(data_dir)
    quota = quotas(session, user_id, limits, applied_statuses, now, [company]).get(company)
    if quota is not None and quota.next_free is not None:
        raise QuotaFull(quota)


def became_sent() -> Subquery:
    """By application_id, at: when each application last became sent, a refusal's undo aside."""
    return (
        select(StateChange.application_id, func.max(StateChange.changed_at).label("at"))
        .where(
            StateChange.to_state == ApplicationState.SENT,
            # undoing a refusal puts the application back to sent: not a new sending
            StateChange.from_state.is_distinct_from(ApplicationState.REFUSED),
        )
        .group_by(StateChange.application_id)
        .subquery()
    )


def _application_dates(
    session: Session, user_id: int, applied_statuses: Collection[str]
) -> list[tuple[str, datetime]]:
    """(company, when) of every application that takes a place, by offer."""
    sent = became_sent()
    rows = session.execute(
        select(
            Offer.company,
            Application.state,
            Application.created_at,
            sent.c.at,
        )
        .join(Application, Application.offer_id == Offer.id)
        .outerjoin(sent, sent.c.application_id == Application.id)
        .where(Application.user_id == user_id, Application.state != ApplicationState.DROPPED)
    )
    dates = [
        (
            company,
            (sent_at or created_at) if state in SENT_STATES else created_at,
        )
        for company, state, created_at, sent_at in rows
    ]
    old_workflow = session.execute(
        select(Offer.company, Offer.updated_at).where(
            Offer.user_id == user_id,
            Offer.origin == OfferOrigin.OLD_WORKFLOW,
            Offer.notion_status.in_(applied_statuses),
            Offer.id.not_in(select(Application.offer_id)),
        )
    )
    return dates + [(company, updated_at) for company, updated_at in old_workflow]
