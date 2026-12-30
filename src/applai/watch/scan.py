"""What a scan reads with, and the two readers it starts with: the scan's sources.

Watch holds what a scan reads with (the network, the agents, applAI's id at Microsoft). read_mail()
reads the job alerts and the replies (applai.watch.mail), and read_linkedin() the screened LinkedIn
offers through the candidate's LinkedIn MCP server within its pacing (applai.watch.linkedin).
What a scan does with an offer once it is read, screening and triage, and when it runs, is
applai.pipeline.scan and applai.pipeline.scanner (ADR 0018): a stage imports no stage above it.
"""

import threading
import time as time_module
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import httpx2
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.orchestrator import TransitionError
from applai.settings import SettingsError
from applai.watch.details import PageError
from applai.watch.linkedin import Progress, describe_linkedin_offers
from applai.watch.mail import CLIENT_ID_VARIABLE, MailAuthError, Mailbox, MailError, read_alerts
from applai.watch.replies import Prepare, read_replies
from applai.watch.unreadable import unread_statuses

# Held while errors are added to a scan's list (read, then written): the scan's end and the
# extension's answers run in other threads, and each would lose the other's errors.
SCAN_ERRORS_LOCK = threading.Lock()
# Errors whose message is written for the candidate; another one is named by its type only.
_PLAIN = (MailError, PageError, AgentError, TransitionError)

type Clock = Callable[[], datetime]  # the time now, aware, in the candidate's time zone
type ServiceReport = Callable[[str], None]  # service id currently used by a running scan


def local_now() -> datetime:
    """The time now in this machine's time zone, the candidate's."""
    return datetime.now().astimezone()


def utc(moment: datetime) -> datetime:
    """UTC without a time zone, as the database keeps times."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def plain(error: Exception, *also: type[Exception]) -> str:
    """An error's message when it is written for the candidate (or is one of also); another
    error is named by its type only: a message from elsewhere may hold a URL with a token, or the
    candidate's data."""
    return str(error).rstrip(".") if isinstance(error, (*_PLAIN, *also)) else type(error).__name__


@dataclass(frozen=True)
class Watch:
    """What a scan reads with: the network, the agents, applAI's application id at Microsoft,
    and how it waits between two LinkedIn reads."""

    http: httpx2.Client
    runner: AgentRunner
    ms_client_id: str | None
    sleep: Callable[[float], None] = time_module.sleep


def read_mail(
    engine: Engine,
    data_dir: Path,
    watch: Watch,
    user_id: int,
    errors: list[str],
    stop: Callable[[], bool],
    prepare: Prepare,
) -> int:
    """Read the job alerts, then the replies until stop; the new offers the alerts gave. A failure
    goes to errors, and the scan goes on. prepare is given each interview round a reply added."""
    if not watch.ms_client_id:
        errors.append(
            f"Outlook is not set up: set {CLIENT_ID_VARIABLE}, then run applai mail login."
        )
        return 0
    offers = 0
    try:
        mailbox = Mailbox(data_dir, watch.ms_client_id, watch.http)
        reading = read_alerts(engine, mailbox, user_id)
        offers = reading.offers
        errors.extend(f"A job alert was not read: {error}." for error in reading.errors)
        unread = read_replies(engine, mailbox, watch.runner, data_dir, user_id, stop, prepare)
        errors.extend(f"A reply was not read, the next scan tries again: {e}." for e in unread)
    except MailAuthError:
        errors.append("Outlook connection expired: run applai mail login.")
    except httpx2.HTTPError:
        errors.append("Outlook could not be reached: the next scan tries again.")
    except Exception as error:
        errors.append(f"Outlook could not be read: {plain(error, SettingsError)}.")
    return offers


def read_linkedin(
    engine: Engine,
    data_dir: Path,
    user_id: int,
    clock: Clock,
    sleep: Callable[[float], None],
    progress: Progress | None,
    report: ServiceReport,
    stop: Callable[[], bool],
    errors: list[str],
    described: Callable[[int], None],
    only: Collection[int] | None = None,
) -> None:
    """Read the screened LinkedIn offers, or only those of these ids, as far as the reader's
    pacing allows."""

    def on_progress(done: int, total: int) -> None:
        report("alert_linkedin")
        if progress:
            progress(done, total)

    try:
        with Session(engine) as session:
            describing = describe_linkedin_offers(
                session,
                lambda: utc(clock()),
                sleep,
                user_id,
                on_progress,
                stop,
                described,
                unread_statuses(data_dir),
                only,
            )
    except Exception as error:
        errors.append(f"linkedin_reads_stopped:{plain(error)}")  # the read ones stay
        return
    errors.extend(describing.errors)  # codes, worded by the page
