"""One job, one application: two offers of one job, from two sites, have one form (#1456).

go_on() runs each time applAI learns the URL of a created application's form: looked for
(texts.capture), fetched by the extension (apply.apply_page), pasted (api.texts), or shown by the
copilot tab before anything is captured (apply.code_fill). When that form is another
application's (watch.match.offer.same_job_form), applAI drops one of the two, moved by form
capture with no label, and the row names the application kept (duplicate_of_id). An application
dropped does not count; one sent does, refused by the company or not.

The older application is kept. But the older may learn its form last, once the candidate works
on the newer one in its tab: then the older is dropped, if nothing of its form was read. One past
created is never dropped here, nor one by hand; one copilot took, only when the form it was just
found to have leaves no other choice, as copilot's click refuses a duplicate (ADR 0014).

Its caller holds the database's write lock (applai.database.hold_write_lock) from before it reads
the application to its commit: of two that learn one form at once, the second sees the first's.
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import Application, Offer
from applai.orchestrator import SENT_STATES, Actor, ApplicationState, move
from applai.watch.match.offer import same_job_form


class DuplicateKept(Exception):
    """A rescue refused: another application with the same form is in progress or sent."""

    def __init__(self, application: Application, offer: Offer) -> None:
        sent = application.state in SENT_STATES
        kept = {"application_id": application.id, "title": offer.title, "company": offer.company}
        self.detail: dict[str, Any] = {"duplicate": kept | {"sent": sent}}
        super().__init__(f"application {application.id} has the same form")


def _with_form(
    session: Session, application: Application, url: str | None
) -> list[tuple[Application, Offer]]:
    """The user's other applications, not dropped, whose form, or whose offer's page, is the form
    at url; those whose form is this application's offer's page too. Oldest first."""
    mine = session.get_one(Offer, application.offer_id)
    rows = session.execute(
        select(Application, Offer)
        .join(Offer, Offer.id == Application.offer_id)
        .where(
            Application.user_id == application.user_id,
            Application.id != application.id,
            Application.state != ApplicationState.DROPPED,
        )
        .order_by(Application.id)
    )
    return [
        (other, offer)
        for other, offer in rows
        if any(
            a is not None and b is not None and same_job_form(a, b, (mine, offer))
            for a, b in ((url, other.form_url), (url, offer.url), (mine.url, other.form_url))
        )
    ]


def _untouched(application: Application) -> bool:
    """Whether applAI may drop it: created, no form read, the candidate not working on it."""
    created = application.state == ApplicationState.CREATED and application.form_fields is None
    return created and application.by_hand_at is None and application.copilot_at is None


def go_on(session: Session, application: Application, url: str | None) -> bool:
    """Whether the application goes on, its form just found at url: True for one past created, by
    hand or with no url. Else each application of the same form is settled with it: one of the
    two is dropped (this module's docstring)."""
    if url is None or application.by_hand_at is not None:
        return True
    if application.state != ApplicationState.CREATED:
        return True
    others = [other for other, _ in _with_form(session, application, url)]
    # one that stays first: when this application is dropped for it, no other one is
    for other in sorted(others, key=lambda o: (_untouched(o), o.state not in SENT_STATES, o.id)):
        newer_first = sorted((application, other), key=lambda a: a.id, reverse=True)
        dropped = next(filter(_untouched, newer_first), application)
        kept = other if dropped is application else application
        dropped.duplicate_of_id = kept.id
        move(session, dropped, ApplicationState.DROPPED, Actor.FORM_CAPTURE)
        if dropped is application:
            application.form_url, application.form_url_error = url, None  # a rescue compares it
            return False
    return True


def rescued(session: Session, application: Application) -> None:
    """Let a rescued duplicate go on as after its accept: the copilot tab it was dropped in is
    forgotten, for a new one or the form_reader. Raises DuplicateKept while another application
    has its form: the caller, whose move holds the write lock, rolls back."""
    if others := _with_form(session, application, application.form_url):
        raise DuplicateKept(*min(others, key=lambda other: other[0].state not in SENT_STATES))
    if application.duplicate_of_id is not None:
        application.duplicate_of_id = application.copilot_at = application.copilot_tab_id = None
