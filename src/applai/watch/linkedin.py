"""The full text of LinkedIn offers, read through the candidate's LinkedIn MCP server.

describe_linkedin_offers() reads every new LinkedIn offer, oldest first, with the server's
get_job_details tool, and moves each new → described, like applai.watch.details does for public
pages. The server is the command line in APPLAI_LINKEDIN_MCP, run over stdio with only the
MCP SDK's safe environment variables: started on a run's first call and kept open across its
waits until the run ends, as it opens a browser; started again on the next call when it dies
or fails. Runs that overlap share it: a scan, a round of the LinkedIn search
(applai.pipeline.linkedin_round), an offer read_linkedin_offer() reads.
A call that fails, or gives no text, records its error on the offer, which stays new and is read
again on a later run, after the offers never tried; after FAILURES_IN_A_ROW of them the run stops
reading.

The same server has tools that act on the candidate's account (connection requests, Easy
Apply): call_tool() refuses every tool but get_job_details and search_jobs, which
applai.watch.account.linkedin_search calls (ADR 0003). Reads, those searches among them, are paced:
at most MAX_READS_PER_DAY per UTC day, at least MIN_INTERVAL apart, failed calls included;
the run waits out the interval holding no transaction, and stops at the daily limit. An
offer it did not reach stays new with no error, and is read on a later run. READING is held for
a whole read, its wait included, so overlapping runs never read at once nor pass a limit, and
each offer is read once.

A call answered one of WARNINGS (LinkedIn limits, restricts or challenges the account) is the
last one: the stop is kept in linkedin_stops, read again before each call by every run, and no
server is started nor called until the candidate's « Reprendre » (account.linkedin_stop).
Neither a restart nor a new day ends it.
"""

import json
import os
import re
import shlex
import threading
import time
from collections.abc import AsyncGenerator, Callable, Collection, Generator, Sequence
from contextlib import ExitStack, asynccontextmanager, contextmanager, suppress
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import Any, cast
from urllib.parse import urlsplit

import anyio
from anyio.from_thread import BlockingPortal, start_blocking_portal
from mcp import ClientSession, MCPError, StdioServerParameters, stdio_client
from mcp.types import CONNECTION_CLOSED, CallToolResult, TextContent
from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, LinkedInRead, Offer, OfferState
from applai.orchestrator import Actor, TransitionError, move
from applai.watch.account.linkedin_stop import WARNINGS, current_stop, keep_stop
from applai.watch.details import Describing, to_read
from applai.watch.page.content import json_at
from applai.watch.page.linkedin_offer import fill_header

COMMAND_VARIABLE = "APPLAI_LINKEDIN_MCP"
TOOL, SEARCH_TOOL = "get_job_details", "search_jobs"  # the only tools applAI calls on the server
MAX_READS_PER_DAY = 50  # module constants until a settings issue
MIN_INTERVAL = timedelta(seconds=10)
FAILURES_IN_A_ROW = 3  # failed calls after which a run stops: LinkedIn may be limiting reads
STOPPED = f"linkedin_scan_stopped:{FAILURES_IN_A_ROW}"  # a code, with the calls that failed
LIMIT = "linkedin_limit"
TIMEOUT = 120.0  # seconds for the server's start, and again for each call: it may open a browser
_JOB_ID = re.compile(r"/jobs/view/(?:[^/]*-)?(\d+)/?$")

READING = threading.Lock()  # held for a whole read of an offer, or a search, by any reader

type Progress = Callable[[int, int], None]  # offers a run went through, and offers it has


class LinkedInError(Exception):
    """A LinkedIn offer that cannot be read through the MCP server.

    Its message is a code, maybe with a detail after ":", that the page words in the
    candidate's language (message.<code> in the locales); never a sentence.
    """


class LinkedInStopped(LinkedInError):
    """The account is not to be used until the candidate resumes; its message is the stop's code.

    warned: this very call was answered the warning; else an earlier one was, and none was made.
    """

    def __init__(self, code: str, warned: bool = False) -> None:
        super().__init__(code)
        self.warned = warned


class ToolRefused(Exception):
    """A call to a tool applAI never calls on the LinkedIn MCP server."""


class LinkedInServer:
    """The server command, started on the first call and kept open for the next until closed.

    A server that fails a call, dies or does not answer in time is stopped, and started again
    on the next call: one start per call at most. Its event loop runs in a thread of its own,
    so the caller may wait between calls holding nothing open but the server.
    """

    def __init__(self, command: str, timeout: float = TIMEOUT) -> None:
        self._command = command
        self._timeout = timeout
        self._open = ExitStack()
        self._portal: BlockingPortal | None = None
        self._client: ClientSession | None = None

    def call_tool(
        self, tool: str, arguments: dict[str, Any], check: Callable[[], None] | None = None
    ) -> str:
        """Call tool with arguments, starting the server if needed; return the text it gives.
        check, run once the server has started, stops the call by raising.

        Refuses, before starting or calling anything, every tool but TOOL and SEARCH_TOOL. Raises
        LinkedInError when the server cannot be started, fails or does not answer in time,
        LinkedInStopped when it answers one of WARNINGS.
        """
        if tool not in (TOOL, SEARCH_TOOL):
            only = f"{TOOL} and {SEARCH_TOOL}"
            raise ToolRefused(f"applAI calls only {only} on the LinkedIn MCP server, not {tool}")
        try:
            argv = shlex.split(self._command)
        except ValueError:
            argv = []
        if not argv:
            raise LinkedInError("linkedin_bad_command")
        try:
            if self._portal is None or self._client is None:
                self._portal = self._open.enter_context(start_blocking_portal())
                self._client = self._open.enter_context(
                    self._portal.wrap_async_context_manager(_session(argv, self._timeout))
                )
        except Exception as error:  # messages may hold the command line, which may hold a token
            self.close()
            raise _failure(error) from None
        if check:
            check()
        try:
            result = self._portal.call(_call, self._client, tool, arguments, self._timeout)
        except Exception as error:  # messages may hold the command line, which may hold a token
            self.close()
            raise _failure(error) from None
        code = json_at(result.meta, "linkedin.dev/error", "code")  # none before 4.30.0
        if isinstance(code, str) and code in WARNINGS:
            raise LinkedInStopped(WARNINGS[code], warned=True)
        if result.is_error:  # the server answered: it stays open for the next call
            raise LinkedInError("linkedin_not_read")
        return _payload([block.text for block in result.content if isinstance(block, TextContent)])

    def close(self) -> None:
        """Stop the server, if started; the next call starts it again."""
        opened, self._open = self._open, ExitStack()
        self._portal = self._client = None
        with suppress(Exception):  # a dead server's own errors on the way out: it is stopped
            opened.close()


_SHARED_LOCK = threading.Lock()
_shared: list[LinkedInServer] = []  # the server open now, once per run that uses it


@contextmanager
def shared_server(command: str) -> Generator[LinkedInServer]:
    """The server overlapping runs share, closed when the last one ends: its browser holds the
    candidate's session, which two servers would open at once."""
    with _SHARED_LOCK:
        server = _shared[0] if _shared else LinkedInServer(command)
        _shared.append(server)
    try:
        yield server
    finally:
        with _SHARED_LOCK:
            _shared.remove(server)
            if not _shared:
                server.close()


def call_tool(
    command: str, tool: str, arguments: dict[str, Any], check: Callable[[], None] | None = None
) -> str:
    """Call tool with arguments on the server overlapping runs share, and return the text.

    Refuses, before starting anything, every tool but TOOL and SEARCH_TOOL. Raises LinkedInError
    when the server cannot be started, fails or does not answer in time.
    """
    with shared_server(command) as server:
        return server.call_tool(tool, arguments, check)


def _failure(error: Exception) -> LinkedInError:
    """The LinkedInError to raise for an error starting or calling the server."""
    cause = _single(error)
    if isinstance(cause, LinkedInError):
        return cause
    if isinstance(cause, TimeoutError):
        return LinkedInError("linkedin_timeout")
    if isinstance(cause, OSError):
        return LinkedInError("linkedin_not_started")
    if isinstance(cause, MCPError) and cause.error.code == CONNECTION_CLOSED:
        return LinkedInError("linkedin_stopped")
    return LinkedInError(f"linkedin_failed:{type(cause).__name__}")


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _refuse_if_stopped(session: Session, user_id: int) -> None:
    if stopped := current_stop(session, user_id):
        raise LinkedInStopped(stopped.code)


def check_stop(session: Session, user_id: int) -> None:
    """_refuse_if_stopped, leaving no transaction open for the call that follows."""
    try:
        _refuse_if_stopped(session, user_id)
    finally:
        session.commit()


def describe_linkedin_offers(
    session: Session,
    clock: Callable[[], datetime] = _utc_now,
    sleep: Callable[[float], None] = time.sleep,
    user_id: int = LOCAL_USER_ID,
    progress: Progress | None = None,
    stop: Callable[[], bool] | None = None,
    described: Callable[[int], None] | None = None,
    applied_statuses: Collection[str] = (),
    only: Collection[int] | None = None,
) -> Describing:
    """Describe the new LinkedIn offers applAI found, as far as the limits allow; commits each.
    The old workflow's are read unless their Notion status is in applied_statuses.

    clock gives UTC times without a time zone; sleep waits a number of seconds. progress,
    when given, hears how many offers the run went through, after each one. stop, when given,
    is checked before each offer and around waits so a running scan can stop cleanly.
    described, when given, hears the id of each offer this run described, once committed.
    only, when given, is the ids of the offers to read, and the one the daily limit stops at
    keeps that as its error.
    A run that meets a stop, its own or another run's, ends with the stop's code as an error.
    """
    describing = Describing()
    offers = [
        offer
        for offer in _new_offers(session, user_id, applied_statuses)
        if _is_linkedin(offer.url) and (only is None or offer.id in only)
    ]
    if offers and (stopped := current_stop(session, user_id)):
        describing.errors.append(stopped.code)  # once: the offers wait with no new error
        return describing
    command = os.environ.get(COMMAND_VARIABLE, "").strip()
    if offers and not command:
        message = "linkedin_not_set"
        for offer in offers:
            offer.detail_error = message
            offer.detail_failed_at = clock()
        describing.errors.append(message)  # once, not once per offer
        session.commit()
        return describing
    failures = 0
    if progress and offers:
        progress(0, len(offers))  # the first call may take a while: the server opens a browser
    with shared_server(command) as server:  # started by the first call, if any
        for done, offer in enumerate(offers, start=1):
            if stop and stop():
                break
            match = _JOB_ID.search(urlsplit(offer.url).path)
            if match is None:
                _fail(describing, offer, "linkedin_no_job_id", clock())
            else:
                job_id = match.group(1)
                try:
                    with READING:
                        now = wait_turn(session, user_id, clock, sleep, stop)
                        session.refresh(offer)  # another part of applAI moves offers
                        new = offer.state == OfferState.NEW
                        if now is None:  # the daily limit or stopped: a later run reads the others
                            if new and only is not None and not (stop and stop()):
                                _fail(describing, offer, LIMIT, clock())
                            break
                        if new:
                            read = _describe(session, offer, server, job_id, now, describing)
                            failures = 0 if read else failures + 1
                        session.commit()  # before another run reads its state
                except LinkedInStopped as warning:
                    describing.errors.append(str(warning))
                    break
            session.commit()
            if described and offer.state == OfferState.DESCRIBED:
                described(offer.id)
            if progress:
                progress(done, len(offers))
            if failures == FAILURES_IN_A_ROW:
                describing.errors.append(STOPPED)
                break
    session.commit()
    return describing


def read_linkedin_offer(session: Session, offer: Offer, url: str, now: datetime) -> str:
    """Read one LinkedIn offer URL through the MCP server within pacing; return its text."""
    _refuse_if_stopped(session, offer.user_id)
    command = os.environ.get(COMMAND_VARIABLE, "").strip()
    if not command:
        raise LinkedInError("linkedin_not_set")
    match = _JOB_ID.search(urlsplit(url).path)
    if match is None:
        raise LinkedInError("linkedin_no_job_id")
    session.commit()  # nothing is held in the database while another run reads
    asked = time.monotonic()
    with READING:
        now += timedelta(seconds=time.monotonic() - asked)  # the call's time, after the wait
        _refuse_if_stopped(session, offer.user_id)  # the run waited for may have been warned
        if not _may_read(session, offer.user_id, now):
            raise LinkedInError(LIMIT)
        session.add(LinkedInRead(user_id=offer.user_id, offer_id=offer.id, read_at=now))
        session.commit()
        try:
            check = partial(check_stop, session, offer.user_id)
            return _posting(call_tool(command, TOOL, {"job_id": match.group(1)}, check))
        except LinkedInStopped as warning:
            if warning.warned:  # kept before another run may read
                keep_stop(session, offer.user_id, str(warning), now)
            raise


def wait_turn(
    session: Session,
    user_id: int,
    clock: Callable[[], datetime],
    sleep: Callable[[float], None],
    stop: Callable[[], bool] | None = None,
) -> datetime | None:
    """Wait until a read is MIN_INTERVAL after the last one; return its time, or None at the
    daily limit or when stopped. No transaction stays open while waiting. Raises LinkedInStopped
    when the account is stopped, maybe by another run during the wait."""
    while True:
        if stop and stop():
            return None
        _refuse_if_stopped(session, user_id)
        now = clock()
        if reads_today(session, now, user_id) >= MAX_READS_PER_DAY:
            return None
        last = _last_read(session, user_id)
        wait = 0.0 if last is None else (last + MIN_INTERVAL - now).total_seconds()
        session.commit()
        if wait <= 0:
            return now
        sleep(wait)


def _describe(
    session: Session,
    offer: Offer,
    server: LinkedInServer,
    job_id: str,
    now: datetime,
    into: Describing,
) -> bool:
    """Read the offer through the server; return whether the call succeeded."""
    # The read counts before the call: a call that fails still reached LinkedIn.
    session.add(LinkedInRead(user_id=offer.user_id, offer_id=offer.id, read_at=now))
    session.commit()
    try:
        check = partial(check_stop, session, offer.user_id)
        description = _posting(server.call_tool(TOOL, {"job_id": job_id}, check))
    except LinkedInStopped as warning:
        if not warning.warned:  # another run's: the offer waits with no new error
            raise
        if offer.state == OfferState.NEW:  # else decided by the candidate during the call
            offer.detail_error, offer.detail_failed_at = str(warning), now
        keep_stop(session, offer.user_id, str(warning), now)  # with the offer's error
        raise
    except LinkedInError as error:
        if offer.state == OfferState.NEW:  # else decided by the candidate during the call
            _fail(into, offer, str(error), now)
        return False
    try:
        move(session, offer, OfferState.DESCRIBED, Actor.WATCH)
    except TransitionError:  # moved by the rest of applAI during the call: it keeps its state
        return True
    offer.description, offer.detail_error = description, None
    fill_header(offer, description)
    into.described += 1
    return True


def _new_offers(
    session: Session, user_id: int, applied_statuses: Collection[str]
) -> Sequence[Offer]:
    """New offers applAI found, those never failed first, then by age."""
    return session.scalars(
        select(Offer)
        .where(
            Offer.user_id == user_id,
            Offer.state == OfferState.NEW,
            to_read(applied_statuses),
        )
        .order_by(Offer.detail_error.is_not(None), Offer.id)
    ).all()


def reads_today(
    session: Session, now: datetime, user_id: int = LOCAL_USER_ID, *which: ColumnElement[bool]
) -> int:
    """The reads, or those where which holds, made on now's UTC day, failed calls included; now
    has no time zone."""
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return (
        session.scalar(
            select(func.count())
            .select_from(LinkedInRead)
            .where(LinkedInRead.user_id == user_id, LinkedInRead.read_at >= day, *which)
        )
        or 0
    )


def _may_read(session: Session, user_id: int, now: datetime) -> bool:
    """Whether a read now stays within the daily limit and the interval between reads."""
    last = _last_read(session, user_id)
    within_interval = last is None or now - last >= MIN_INTERVAL
    return reads_today(session, now, user_id) < MAX_READS_PER_DAY and within_interval


def _last_read(session: Session, user_id: int) -> datetime | None:
    return session.scalar(
        select(func.max(LinkedInRead.read_at)).where(LinkedInRead.user_id == user_id)
    )


def _posting(text: str) -> str:
    """The posting's text in get_job_details's JSON; raises LinkedInError when it has none."""
    try:
        details = json.loads(text)
    except json.JSONDecodeError:
        raise LinkedInError("linkedin_not_json") from None
    posting = json_at(details, "sections", "job_posting")
    if isinstance(posting, str) and posting.strip():
        return posting.strip()  # kept even with a section error: maybe incomplete, still text
    kind = json_at(details, "section_errors", "job_posting", "error_type")
    reason = f":{kind}" if isinstance(kind, str) and kind else ""
    raise LinkedInError(f"linkedin_no_text{reason}")


@asynccontextmanager
async def _session(argv: list[str], timeout: float) -> AsyncGenerator[ClientSession]:
    """The started server, open until the block ends; starting it fails after timeout."""
    server = StdioServerParameters(command=argv[0], args=argv[1:])
    async with stdio_client(server) as (read, write), ClientSession(read, write) as client:
        with anyio.fail_after(timeout):
            await client.initialize()
        yield client


async def _call(
    client: ClientSession, tool: str, arguments: dict[str, Any], timeout: float
) -> CallToolResult:
    with anyio.fail_after(timeout):
        return await client.call_tool(tool, arguments)


def _payload(texts: list[str]) -> str:
    """The JSON object block when the server adds extra text (e.g. an update notice), else all."""
    for text in texts:
        try:
            if isinstance(json.loads(text), dict):
                return text
        except json.JSONDecodeError:
            continue
    return "".join(texts)


def _fail(describing: Describing, offer: Offer, error: str, failed_at: datetime) -> None:
    """Record on the offer why it could not be read; it stays new."""
    offer.detail_error = error
    offer.detail_failed_at = failed_at
    describing.errors.append(f"linkedin_offer:{offer.id}:{error}")


def _is_linkedin(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    return host == "linkedin.com" or host.endswith(".linkedin.com")


def _single(error: BaseException) -> BaseException:
    """The one exception inside nested exception groups, or the group itself."""
    while isinstance(error, BaseExceptionGroup):
        inner: tuple[BaseException, ...] = cast(BaseExceptionGroup[BaseException], error).exceptions
        if len(inner) != 1:
            break
        error = inner[0]
    return cast(BaseException, error)
