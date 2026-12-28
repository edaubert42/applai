"""The search of LinkedIn's public offers page, on a schedule of its own beside the scans.

tick() runs every few minutes while applAI does (applai.app), and searches from OPENS to CLOSES on
weekdays, the candidate's time, when applai.watch.page.linkedin_search says one is due: that is
kept in the database before the request, so a restart or a second run never asks again too soon.
It is no scan and writes no Scan row. Its new offers are screened as they are added, so a scan
running meanwhile never reads one unscreened; those that pass are read and triaged at once
(applai.pipeline.linkedin_round), with those a round that stopped left unread. What went wrong is
kept on the search's row until it is read again, and on the last scan, where the candidate sees
it.

From the REFUSALS-th refusal in a row of a search, the candidate's account runs it instead, within
its limits (applai.watch.account.linkedin_search): its offers follow the same path, and the
refusal then says so. A page that did not load is no refusal: it neither counts nor resets the
count, which only an answer of the public page does.
"""

import threading
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, LinkedInSearch, Offer, OfferState
from applai.offers.screening import screen_offer
from applai.pipeline.linkedin_round import Round
from applai.pipeline.scan import cancellable_sleep
from applai.pipeline.scan_reads import add_errors, last_scan
from applai.profile import Profile, ProfileError, load_profile
from applai.text import has_words
from applai.watch.account.linkedin_search import account_search
from applai.watch.account.linkedin_stop import without_ended
from applai.watch.linkedin import LinkedInError, LinkedInStopped
from applai.watch.notion import applied_statuses
from applai.watch.page import linkedin_search as search
from applai.watch.scan import SCAN_ERRORS_LOCK, Clock, Watch, utc
from applai.watch.wttj import Match, add_matches

OPENS, CLOSES = 8, 20  # hours of the candidate's day
REFUSALS = 2  # in a row of one search, before the candidate's account runs it


def tick(
    engine: Engine, data_dir: Path, watch: Watch, clock: Clock, cancel: threading.Event
) -> None:
    """Read the search due now, if any, add its new offers, then read and triage them until
    cancel is set."""
    asked_at = clock()
    try:
        profile = load_profile(data_dir)
    except ProfileError:  # nothing is found unscreened: the scan says why
        return
    due = None
    with SCAN_ERRORS_LOCK, Session(engine) as session, session.begin():
        hold_write_lock(session)
        _drop_gone(session, profile)  # a search split or removed is never read again to clear it
        if asked_at.weekday() < 5 and OPENS <= asked_at.hour < CLOSES:
            due = search.take_next(session, profile, utc(asked_at), LOCAL_USER_ID)
    if due is None:
        return
    query, url, catching_up = due
    run = Round(engine, data_dir, watch, clock, cancel)
    full, refusal = False, None
    try:
        matches, full = search.read_search(watch.http, url)
    except search.SearchError as error:
        refusal = f"{error}:{clock():%H:%M}"
        found = _search_with_account(run, profile, query, refusal)
        if found is None:
            return
        matches = found
    words = profile.triage.linkedin_title_words
    kept = [m for m in matches if not words or any(has_words(m.title, word) for word in words)]
    statuses = applied_statuses(data_dir)
    with SCAN_ERRORS_LOCK, Session(engine) as session, session.begin():
        hold_write_lock(session)  # the offers a scan adds meanwhile are known, or wait
        row = _row(session, query)
        row.read_at = utc(asked_at)
        if refusal:  # the account answered: said until the public page does
            code, over = search.by_account(refusal), refusal
        else:
            row.refusals, row.account_error = 0, None
            over = search.full(query)
            # Full after a long pause says nothing of the search: what was said of it stays.
            code = over if full and (not catching_up or row.error == over) else None
        scan = last_scan(session)
        if scan is not None and not full:
            scan.errors = [error for error in scan.errors if error != over]
        row.error = code
        _drop_gone(session, profile)
        add_errors(session, [code] if code else [])
        add_matches(session, kept, utc(asked_at), source=search.SOURCE)
        unread = select(Offer).where(  # one that failed to be read waits for the next scan
            Offer.user_id == LOCAL_USER_ID,
            Offer.source == search.SOURCE,
            Offer.state == OfferState.NEW,
            Offer.detail_error.is_(None),
        )
        offers = session.scalars(unread.order_by(Offer.id)).all()
        to_read = [o.id for o in offers if not screen_offer(session, o, profile, statuses)]
    run.read(profile, to_read)


def _search_with_account(
    run: Round, profile: Profile, query: str, failure: str
) -> list[Match] | None:
    """Keep why the public page gave no offers, then the offers the candidate's account finds
    instead; none when it is not to run the search, or could not: why is kept beside failure."""
    with SCAN_ERRORS_LOCK, Session(run.engine) as session, session.begin():
        hold_write_lock(session)
        row = _row(session, query)
        row.asked_at = utc(run.clock())  # the hour's wait starts at the failure
        row.error, row.account_error = failure, None
        refused = not failure.startswith(search.NOT_LOADED)
        row.refusals += refused
        _drop_gone(session, profile)
        add_errors(session, [failure])
        if not refused or row.refusals < REFUSALS:
            return None
    # LinkedIn's search ignores quotes, and any place but one among the words.
    keywords = f"{query} {profile.targets.linkedin_place.strip()}".replace('"', "")
    sleep = cancellable_sleep(run.watch.sleep, run.cancel)
    try:
        with Session(run.engine) as session:
            return account_search(
                session, keywords, lambda: utc(run.clock()), sleep, run.cancel.is_set
            )
    except LinkedInStopped as stopped:
        code = str(stopped)  # as a scan says it, until the candidate resumes
    except LinkedInError as error:
        code = f"{search.ACCOUNT}:{error}"
    with SCAN_ERRORS_LOCK, Session(run.engine) as session, session.begin():
        hold_write_lock(session)
        kept = without_ended(session, LOCAL_USER_ID, [code])
        _row(session, query).account_error = kept[0] if kept else None
        add_errors(session, kept)
    return None


def _row(session: Session, query: str) -> LinkedInSearch:
    mine = select(LinkedInSearch).where(LinkedInSearch.user_id == LOCAL_USER_ID)
    return session.scalars(mine.where(LinkedInSearch.query == query)).one()


def _drop_gone(session: Session, profile: Profile) -> None:
    """Take off the last scan what no search says any more."""
    scan = last_scan(session)
    if scan is not None:
        scan.errors = search.without_gone(session, scan.errors, profile, LOCAL_USER_ID)
