"""A LinkedIn search run with the candidate's account, when the public page refuses it
(applai.pipeline.linkedin_search).

account_search() makes one call to the MCP server's search_jobs: the last 24 hours, one page. It
counts as a read of applai.watch.linkedin, whose limits, lock and stops it shares, and as one of
MAX_SEARCHES a UTC day; it is kept, without an offer, before the call, so a failed one counts, a
restart included.

The server gives the offers' ids, and the page's text, with their titles in the same order among
what is no result. A row of paragraphs joined by "·" ends each result, whose first three are its
title, its company and its place; when the results are not as many as the ids, none is kept.
"""

import json
import os
import re
from collections.abc import Callable
from datetime import datetime
from functools import partial
from itertools import groupby
from typing import cast

from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, LinkedInRead
from applai.watch.account.linkedin_stop import keep_stop
from applai.watch.linkedin import (
    COMMAND_VARIABLE,
    LIMIT,
    READING,
    SEARCH_TOOL,
    LinkedInError,
    LinkedInStopped,
    call_tool,
    check_stop,
    reads_today,
    wait_turn,
)
from applai.watch.page.content import json_at
from applai.watch.page.linkedin_search import OFFER_URL
from applai.watch.wttj import Match

MAX_SEARCHES = 10  # a UTC day, among its MAX_READS_PER_DAY reads
SEARCHES = "linkedin_search_limit"  # with MAX_SEARCHES
UNREADABLE = "linkedin_search_unreadable"
TITLES = "linkedin_search_titles"  # with the titles read, and the offers there are
_JOIN = ["·"]  # the paragraph between two of a result's last ones
_MORE = "Nous avons trouvé plus de résultats"  # how the sentence between two results starts


def account_search(
    session: Session,
    keywords: str,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
    stop: Callable[[], bool],
) -> list[Match] | None:
    """The offers LinkedIn gives the account for keywords, none when stop came before the call.

    clock gives UTC times without a time zone. Raises LinkedInStopped when the account is stopped,
    by this very call or before, else LinkedInError, its message the code of why.
    """
    check_stop(session, LOCAL_USER_ID)
    command = os.environ.get(COMMAND_VARIABLE, "").strip()
    if not command:
        raise LinkedInError("linkedin_not_set")
    with READING:
        a_search = LinkedInRead.offer_id.is_(None)
        if reads_today(session, clock(), LOCAL_USER_ID, a_search) >= MAX_SEARCHES:
            raise LinkedInError(f"{SEARCHES}:{MAX_SEARCHES}")
        now = wait_turn(session, LOCAL_USER_ID, clock, sleep, stop)
        if now is None:
            if stop():
                return None
            raise LinkedInError(LIMIT)
        session.add(LinkedInRead(user_id=LOCAL_USER_ID, read_at=now))
        session.commit()
        asks = {"keywords": keywords, "date_posted": "past_24_hours", "max_pages": 1}
        try:
            check = partial(check_stop, session, LOCAL_USER_ID)
            answer = call_tool(command, SEARCH_TOOL, asks, check)
        except LinkedInStopped as warning:
            if warning.warned:  # kept before another run may read
                keep_stop(session, LOCAL_USER_ID, str(warning), now)
            raise
    return _offers(answer)


def _offers(answer: str) -> list[Match]:
    """The offers of search_jobs's JSON; raises LinkedInError when it does not give each one."""
    try:
        found = json.loads(answer)
    except json.JSONDecodeError:
        raise LinkedInError("linkedin_not_json") from None
    given, page = json_at(found, "job_ids"), json_at(found, "sections", "search_results")
    if not isinstance(given, list) or not isinstance(page, str) or not page.strip():
        raise LinkedInError(UNREADABLE)
    ids = [str(each) for each in cast(list[object], given)]
    # No id is never a read search: the page may be a sign-in one, or hold results.
    if not ids or not all(re.fullmatch(r"[0-9]+", each) for each in ids):
        raise LinkedInError(UNREADABLE)
    offers = _results(page)
    if len(offers) != len(ids):
        raise LinkedInError(f"{TITLES}:{len(offers)}:{len(ids)}")
    for offer, job_id in zip(offers, ids, strict=True):
        offer.url = f"{OFFER_URL}{job_id}"
    return offers


def _results(page: str) -> list[Match]:
    """The title, company and place of each result in the page's text, in its order."""
    lines = [" ".join(line.split()) for line in page.splitlines()]
    paragraphs = [list(some) for filled, some in groupby(lines, bool) if filled]
    blocks: list[list[list[str]]] = [[]]  # the header, each result, what follows the last one
    for before, paragraph, after in zip(
        [[], *paragraphs], paragraphs, [*paragraphs[1:], []], strict=False
    ):
        blocks[-1].append(paragraph)
        if before == _JOIN != after:
            blocks.append([])
    found: list[Match] = []
    for block in blocks[1:-1]:
        if block[0][0].startswith(_MORE):
            del block[0]
        match block:
            # A line above the title is the title with a mention. A full stop ends a sentence.
            case [[*_, title], [company], [location], *_] if not title.endswith("."):
                found.append(Match(title=title, company=company, location=location))
            case _:
                pass
    return found
