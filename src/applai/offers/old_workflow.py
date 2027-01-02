"""The old workflow's offers on the Applications board (applai.applications): the group of each, as
its Notion status says (applai.watch.notion.status_groups), and which ones have no row, an
application of applAI standing for them."""

from collections.abc import Iterable, Mapping
from datetime import UTC, date, datetime

from sqlalchemy import or_, select
from sqlalchemy.orm import Session, defer

from applai.models import Application, Offer, OfferOrigin
from applai.offers.earlier import folded_title
from applai.orchestrator import ApplicationState
from applai.watch.match.offer import company_names

# An application of applAI sent, its offer, and when it was, in UTC.
type Send = tuple[Application, Offer, datetime]


def _same_send(row: Offer, offer: Offer, sent_on: date) -> bool:
    """Whether an offer of the old workflow and an application of applAI, sent on sent_on, are one:
    the same company (company_names), title (folded_title) and day, and no two contracts. Unsure
    (no day, no title left), they are not."""
    # shortcut: two cities in parentheses are not told apart, add them if both are sent in one day
    title = folded_title(row.title)
    return (
        row.notion_sent_on == sent_on
        and title != ""
        and title == folded_title(offer.title)
        and not company_names(row.company).isdisjoint(company_names(offer.company))
        and (row.contract_type or offer.contract_type) == (offer.contract_type or row.contract_type)
    )


def _has(application: Application, group: str) -> bool:
    """Whether the application has the reply an old workflow offer's group says, if it says one. An
    interview says more than an exchange; an archive is no reply."""
    if group == "refused":
        return application.state == ApplicationState.REFUSED
    if group == "interviews":
        return application.interview_at is not None
    if group == "exchanges":
        return application.exchange_at is not None or application.interview_at is not None
    return True


def listed(
    session: Session, user_id: int, groups: Mapping[str, str], sends: Iterable[Send]
) -> list[tuple[str, Offer]]:
    """Each offer of the old workflow with a row on the board, and its group.

    groups: the group of each Notion status that says the candidate applied. An offer without a
    status is archived; one with any other is a to-do, which shows on review
    (watch.details.to_read).
    sends: the applications of applAI sent. An offer that is one of them has no row, unless Notion
    says a reply the application does not have: both show, so that the reply is not lost.
    """
    sent = [
        (application, offer, at.replace(tzinfo=UTC).astimezone().date())
        for application, offer, at in sends
    ]
    offers = session.scalars(
        select(Offer)
        .options(defer(Offer.description))
        .where(
            Offer.user_id == user_id,
            Offer.origin == OfferOrigin.OLD_WORKFLOW,
            or_(Offer.notion_status.is_(None), Offer.notion_status.in_(groups)),
            Offer.id.not_in(select(Application.offer_id)),
        )
    )
    rows: list[tuple[str, Offer]] = []
    for row in offers:
        group = "archived" if row.notion_status is None else groups[row.notion_status]
        if not any(_has(ours, group) and _same_send(row, offer, on) for ours, offer, on in sent):
            rows.append((group, row))
    return rows
