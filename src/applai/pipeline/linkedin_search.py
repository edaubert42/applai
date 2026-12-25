"""The search of LinkedIn's public offers page, on a schedule of its own beside the scans.

tick() runs every few minutes while applAI does (applai.app), and searches from OPENS to CLOSES on
weekdays, the candidate's time, when applai.watch.page.linkedin_search says one is due: that is
kept in the database before the request, so a restart or a second run never asks again too soon.
It is no scan and writes no Scan row. Its new offers are screened as they are added, so a scan
running meanwhile never reads one unscreened; those that pass are read and triaged at once
(applai.pipeline.linkedin_round), with those a round that stopped left unread. What went wrong is
kept on the search's row until it is read again, and on the last scan, where the candidate sees
it.
"""

import threading
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, LinkedInSearch, Offer, OfferState
from applai.offers.screening import screen_offer
from applai.pipeline.linkedin_round import Round
from applai.pipeline.scan_reads import add_errors, last_scan
from applai.profile import ProfileError, load_profile
from applai.text import has_words
from applai.watch.notion import applied_statuses
from applai.watch.page import linkedin_search as search
from applai.watch.scan import SCAN_ERRORS_LOCK, Clock, Watch, utc
from applai.watch.wttj import Match, add_matches

OPENS, CLOSES = 8, 20  # hours of the candidate's day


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
        scan = last_scan(session)
        if scan is not None:  # a search split or removed is never read again to clear it
            scan.errors = search.without_gone(scan.errors, profile)
        if asked_at.weekday() < 5 and OPENS <= asked_at.hour < CLOSES:
            due = search.take_next(session, profile, utc(asked_at), LOCAL_USER_ID)
    if due is None:
        return
    query, url = due
    matches: list[Match] = []
    full, failure = False, None
    try:
        matches, full = search.read_search(watch.http, url)
    except search.SearchError as error:
        failure = f"{error}:{clock():%H:%M}"
    words = profile.triage.linkedin_title_words
    kept = [m for m in matches if not words or any(has_words(m.title, word) for word in words)]
    statuses = applied_statuses(data_dir)
    with SCAN_ERRORS_LOCK, Session(engine) as session, session.begin():
        hold_write_lock(session)  # the offers a scan adds meanwhile are known, or wait
        mine = select(LinkedInSearch).where(LinkedInSearch.user_id == LOCAL_USER_ID)
        row = session.scalars(mine.where(LinkedInSearch.query == query)).one()
        if failure:
            row.asked_at = utc(clock())  # the hour's wait starts at the failure
        else:
            row.read_at = utc(asked_at)
            scan = last_scan(session)
            if scan is not None and not full:
                scan.errors = [error for error in scan.errors if error != search.full(query)]
        row.error = code = failure or (search.full(query) if full else None)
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
    if not failure:
        Round(engine, data_dir, watch, clock, cancel).read(profile, to_read)
