"""The offer page that gives an accepted offer's form URL (texts.capture.WAITING).

An accepted offer from LinkedIn, JobTeaser or Welcome to the Jungle waits for its job page, and a
board's offer for its Google Jobs search (google_waiting), before its form's URL is known. The
extension fetches each page once, with the browser's session, clicking nothing, and sends back its
HTML, or a failure. waiting() lists the pages to read, with the URL to open: the offer page, or
that search. received() takes the form's URL from the page's Postuler link, or records an error
asking the candidate to paste one; a search's card, with its employer or ATS link, is the form,
and with none, or a failure, the form is found as without the search (texts.capture). failed()
records why there is none. One answer ends the wait, never asked again; a URL pasted meanwhile is
kept (409). The page of an accepted offer is checked for a closed offer too (offers.closed): a
closed offer is not listed again, nor its link used.

Each page is read, and its link followed, outside any session: a slow page holds no database lock.
The functions open and close their own sessions, and raise Refused with the HTTP status and
reason, 503 included when a search is answered without the watch's HTTP client (none).
"""

from datetime import datetime

import httpx2
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.offers import closed
from applai.offers.duplicates import go_on
from applai.orchestrator import ApplicationState
from applai.texts.capture import (
    GOOGLE_WAITING,
    WAITING,
    FormNotFound,
    found_by_search,
    jobteaser_apply_url,
    landed,
    linkedin_apply_url,
    on_wttj_job,
    wttj_apply_url,
)
from applai.watch.account.linkedin_stop import current_stop
from applai.watch.details import on_jobteaser, on_linkedin
from applai.watch.google import jobs_search_url


class Refused(Exception):
    """An answer that records nothing, with its reason; status is the HTTP answer's."""

    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        super().__init__(reason)


def _waiting(session: Session, application_id: int) -> Application:
    """An application waiting for its offer's page; 404, or 409 once not, or by hand
    (applai.apply.by_hand)."""
    application = session.get(Application, application_id)
    if application is None or application.user_id != LOCAL_USER_ID:
        raise Refused(404, "no such application")
    if (
        application.state != ApplicationState.CREATED
        or application.form_url is not None
        or application.form_url_error not in WAITING
        or application.by_hand_at is not None
    ):
        raise Refused(409, f"Application {application_id} is not waiting for a page.")
    return application


def _waiting_search(session: Session, application_id: int) -> Application:
    application = _waiting(session, application_id)
    if application.form_url_error != GOOGLE_WAITING:
        raise Refused(409, f"Application {application_id} is not waiting for a search.")
    return application


def waiting(session: Session) -> list[tuple[int, str]]:
    """The application ids and the URLs to open of the pages the extension is to fetch, once
    each: an answer, even a failure, ends the wait."""
    rows = session.execute(
        select(Application, Offer)
        .join(Offer, Offer.id == Application.offer_id)
        .where(
            Application.user_id == LOCAL_USER_ID,
            Application.state == ApplicationState.CREATED,
            Application.form_url.is_(None),
            Application.form_url_error.in_(WAITING),
            Application.by_hand_at.is_(None),  # no agent reads its form (applai.apply.by_hand)
            Offer.closed_at.is_(None),  # the site closed it: its page has no link to use
        )
        .order_by(Application.id)
    )
    listed = [(a, o, a.form_url_error == GOOGLE_WAITING) for a, o in rows]
    stopped = current_stop(session, LOCAL_USER_ID)  # then no LinkedIn page: it uses the account
    return [
        (a.id, jobs_search_url(o.title, o.company) if search else o.url)
        for a, o, search in listed
        if search
        or (on_linkedin(o.url) and not stopped)
        or on_jobteaser(o.url)
        or on_wttj_job(o.url)
    ]


def _search_waits(engine: Engine, application_id: int) -> bool:
    """Whether the page waited for is the Google Jobs search of a board's offer; 404, 409."""
    with Session(engine) as session:
        return _waiting(session, application_id).form_url_error == GOOGLE_WAITING


def _record(
    session: Session, application: Application, found: str | None, error: str | None
) -> None:
    """Record the form's URL, or why there is none, and commit; a form that is another
    application's drops one of the two (applai.offers.duplicates)."""
    application.form_url, application.form_url_error = found, error
    go_on(session, application, found)
    session.commit()


def _searched(
    engine: Engine, application_id: int, html: str | None, http: httpx2.Client | None
) -> None:
    """Record the form found by a board's offer's Google Jobs search, or with none, or no page
    (html None), as without it (texts.capture.found_by_search). A URL pasted meanwhile is kept
    (409)."""
    if http is None:
        raise Refused(503, "The watch is off: applAI was started without it.")
    with Session(engine) as session:
        offer = session.get_one(Offer, _waiting_search(session, application_id).offer_id)
    # Read and followed outside any session: a slow page holds no database lock.
    found, error = found_by_search(offer, html, http)
    with Session(engine) as session:
        hold_write_lock(session)
        _record(session, _waiting_search(session, application_id), found, error)


def received(
    engine: Engine,
    application_id: int,
    html: str,
    http: httpx2.Client | None,
    now: datetime,
) -> bool:
    """Record the form's URL found in an offer page's HTML, or why there is none. False when the
    offer is closed on its site: no link is looked for, none is used."""
    if _search_waits(engine, application_id):
        _searched(engine, application_id, html, http)
        return True
    with Session(engine) as session:
        offer = session.get_one(Offer, _waiting(session, application_id).offer_id)
        offer_url = offer.url
        is_closed = closed.read_in_browser(session, offer, html, now)
        session.commit()
    if is_closed:
        return False
    find = (
        jobteaser_apply_url
        if on_jobteaser(offer_url)
        else wttj_apply_url
        if on_wttj_job(offer_url)
        else linkedin_apply_url
    )
    try:  # found and followed outside any session: a slow redirect holds no database lock
        found, error = landed(find(offer_url, html), http), None
    except FormNotFound as not_found:
        found, error = None, str(not_found)
    with Session(engine) as session:
        hold_write_lock(session)
        _record(session, _waiting(session, application_id), found, error)
    return True


def failed(
    engine: Engine, application_id: int, status: int | None, http: httpx2.Client | None
) -> None:
    """Record an offer page the extension could not fetch; a Google Jobs search that failed
    finds the form as without it."""
    if _search_waits(engine, application_id):
        return _searched(engine, application_id, None, http)
    with Session(engine) as session:
        application = _waiting(session, application_id)
        application.form_url_error = f"page_http:{status}" if status else "page_not_read:NotFetched"
        session.commit()
