"""The scan's order: the watch finding new offers, and what each one goes through (ADR 0018).

run_scan() reads the job alerts and the replies (applai.watch.scan, applai.watch.mail), preparing
the sheet of each interview round a reply adds (applai.pipeline.prep_sheet), and the old workflow's
Notion database (watch.notion), so « Déjà postulé » knows its offers; then it screens each new
offer and reads its page (applai.offers.screening, applai.watch.details), reads the screened
LinkedIn offers through the candidate's LinkedIn MCP server within its pacing
(applai.watch.linkedin), and triages each offer as soon as it is read (applai.offers.triage), so a
stopped scan keeps every triage it made; at the end it triages the described offers read before or
by the extension, then gives the sent applications' Notion rows the logos they miss
(applai.pipeline.row_logos). JobTeaser's pages are left to the applAI extension
(applai.api.browser). Before that, it screens the waiting offers again when the profile changed,
and reads each waiting offer's page once a day to set aside the closed ones
(applai.offers.screening, applai.offers.closed). A failure is recorded in plain words and the scan
goes on: one offer's never stops the others. Without the profile nothing is screened, so nothing is
read or triaged unscreened.

When it runs, at the slots of the day and by hand, is applai.pipeline.scanner.
"""

import threading
import time as time_module
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC
from functools import partial
from pathlib import Path

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner, AlreadyRunning, FailureKind
from applai.models import LOCAL_USER_ID, Offer, OfferOrigin, OfferState
from applai.offers.closed import check_closed
from applai.offers.screening import rescreen_waiting, screen_offer, screen_read_title
from applai.offers.triage import TriageError, triage_offer
from applai.orchestrator import StaleStateError
from applai.pipeline.prep_sheet import prepare_added
from applai.pipeline.row_logos import fill_logos
from applai.pipeline.short_link import Landed, hand_over, watching_landing
from applai.profile import Profile, ProfileError, load_profile
from applai.watch.aside import CLOSED, set_aside
from applai.watch.details import (
    PageError,
    describe_offer,
    offer_removed,
    on_linkedin,
    read_by_extension,
    read_in_tab,
    to_read,
)
from applai.watch.linkedin import Progress
from applai.watch.notion import applied_statuses, sync_for_scan
from applai.watch.scan import (
    Clock,
    ServiceReport,
    Watch,
    local_now,
    plain,
    read_linkedin,
    read_mail,
)
from applai.watch.unreadable import not_http, page_failed, unread_statuses

_CAUSES = {  # what the candidate reads of an agent's failure
    FailureKind.RATE_LIMIT: "limite d'usage atteinte",
    FailureKind.OVERLOADED: "API surchargée",
    FailureKind.API_ERROR: "erreur de l'API",
    FailureKind.UNKNOWN: "cause inconnue",
    FailureKind.TIMEOUT: "délai dépassé",
    FailureKind.CLI_MISSING: "commande claude introuvable",
    FailureKind.UNREADABLE_OUTPUT: "réponse illisible",
    FailureKind.SCHEMA_MISMATCH: "réponse non conforme",
    FailureKind.NO_RECORDING: "enregistrement absent",
}


@dataclass
class Found:
    new_offers: int = 0
    errors: list[str] = field(default_factory=list[str])


def scan_plain(error: Exception) -> str:
    """plain() for the errors of a scan, which add Triage's, written for the candidate."""
    return plain(error, TriageError)


class Triaging:
    """Triages the offers a scan, or a round of the LinkedIn search, read; a failure goes to
    errors and leaves the offer described for the next scan. An offer that is no longer described,
    triaged by an overlapping run or decided by the candidate, is no failure."""

    def __init__(
        self, engine: Engine, runner: AgentRunner, profile: Profile, errors: list[str]
    ) -> None:
        self._engine, self._runner, self._profile, self._errors = engine, runner, profile, errors
        self._failed: dict[FailureKind, tuple[int, int]] = {}  # its error's place, its offers

    def __call__(self, offer_id: int) -> None:
        try:
            if screen_read_title(self._engine, offer_id, self._profile) is None:
                triage_offer(self._runner, self._engine, offer_id, self._profile)
        except AlreadyRunning:  # another run, or its page's Triage (applai.api.browser), keeps it
            pass
        except Exception as error:
            with Session(self._engine) as session:
                if session.get_one(Offer, offer_id).state == OfferState.DESCRIBED:
                    self._record(offer_id, error)

    def _record(self, offer_id: int, error: Exception) -> None:
        if not isinstance(error, AgentError):
            self._errors.append(f"Offer {offer_id} was not triaged: {scan_plain(error)}.")
            return
        # One line for the offers that failed the same way.
        at, count = self._failed.get(error.kind, (len(self._errors), 0))
        count += 1
        self._errors[at : at + 1] = [
            f"Tri impossible pour {count} offre{'s' if count > 1 else ''} : "
            f"{_CAUSES[error.kind]}. Nouvel essai au prochain scan."
        ]
        self._failed[error.kind] = (at, count)


def run_scan(
    engine: Engine,
    data_dir: Path,
    watch: Watch,
    user_id: int = LOCAL_USER_ID,
    clock: Clock = local_now,
    progress: Progress | None = None,
    on_service: ServiceReport | None = None,
    cancel: threading.Event | None = None,
) -> Found:
    """Find the new offers, and take each as far as Triage; return what the scan found.

    progress hears how far the LinkedIn reads went, after each offer; on_service hears each
    service id the scan uses as it reaches it; cancel, when set, stops cleanly after the
    current item.
    """
    report: ServiceReport = on_service or ignore_service
    stopped = cancel.is_set if cancel is not None else _never_stop
    found = Found()
    report("mailbox")
    prepare = partial(prepare_added, engine, data_dir, watch.runner)
    found.new_offers = read_mail(engine, data_dir, watch, user_id, found.errors, stopped, prepare)
    sync_for_scan(engine, data_dir)  # before any triage: « Déjà postulé » needs the old rows
    if stopped():
        return found
    try:
        profile = load_profile(data_dir)
    except ProfileError as error:
        found.errors.append(f"No offer was screened: {error}")
        return found
    rescreen_waiting(engine, data_dir)  # a rule added to the profile reaches the waiting offers
    now = clock().astimezone(UTC).replace(tzinfo=None)
    found.errors += check_closed(engine, watch.http, now, user_id)
    if stopped():
        return found
    tried: set[int] = set()
    triaging = Triaging(engine, watch.runner, profile, found.errors)

    def triage(offer_id: int) -> None:
        tried.add(offer_id)
        report("triage")
        triaging(offer_id)

    for offer_id in _offers(engine, OfferState.NEW, user_id, data_dir):
        if stopped():
            return found
        if read_new_offer(engine, data_dir, watch, profile, offer_id, found.errors, report):
            triage(offer_id)  # at once, so a stop keeps the triage of every offer read
    if stopped():
        return found
    sleep = cancellable_sleep(watch.sleep, cancel)
    read_linkedin(
        engine, data_dir, user_id, clock, sleep, progress, report, stopped, found.errors, triage
    )
    if stopped():
        return found
    for offer_id in _offers(
        engine, OfferState.DESCRIBED, user_id, data_dir
    ):  # read before, or elsewhere
        if stopped():
            return found
        if offer_id not in tried:
            triage(offer_id)
    found.errors += fill_logos(engine, data_dir, stopped)  # last: Glassdoor's come meanwhile
    return found


def ignore_service(_service: str) -> None:
    pass


def read_new_offer(
    engine: Engine,
    data_dir: Path,
    watch: Watch,
    profile: Profile,
    offer_id: int,
    errors: list[str],
    report: ServiceReport = ignore_service,
) -> bool:
    """Screen a new offer and read its page, except LinkedIn's and the extension's, which have
    their own readers; whether it is now described. A page the site took down (HTTP 404 or 410)
    sets the offer aside as closed; another failure goes to errors, the offer staying new for the
    next scan; an offer another reader took meanwhile (api.browser) is left to it."""
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        if offer.state != OfferState.NEW:
            return False
        try:
            url = offer.url
            if screen_offer(session, offer, profile, applied_statuses(data_dir)) is None and not (
                on_linkedin(url) or read_by_extension(url)
            ):
                if offer.source:
                    report(offer.source)
                try:
                    if not not_http(session, offer):  # else set aside: nothing to read
                        describe_offer(session, offer, data_dir, watching_landing(watch.http, url))
                except Landed as landed:  # the extension reads it, at the landing URL
                    hand_over(session, offer, landed.url, landed.refused)
                except PageError as error:
                    if not offer_removed(str(error)):
                        # A 403 counts nothing: the extension reads it in a tab, and counts.
                        if offer.origin == OfferOrigin.OLD_WORKFLOW and not read_in_tab(offer):
                            page_failed(session, offer)  # stale: caught below
                        raise
                    offer.detail_error = None
                    set_aside(session, offer, CLOSED)  # stale: caught below
        except StaleStateError:
            return False  # rolled back as the session closes
        except PageError as error:  # recorded on the offer too: committed below
            session.flush()  # the write lock: the extension's read of it commits before or after
            if session.scalar(select(Offer.state).where(Offer.id == offer_id)) != offer.state:
                return False  # the extension read it meanwhile: its read stays, ours rolls back
            errors.append(f"Offer {offer_id}: its page was not read: {error}.")
        except Exception as error:
            session.rollback()
            errors.append(f"Offer {offer_id} was not screened nor read: {scan_plain(error)}.")
        session.commit()
        return offer.state == OfferState.DESCRIBED


def _never_stop() -> bool:
    return False


def cancellable_sleep(
    sleep: Callable[[float], None], cancel: threading.Event | None
) -> Callable[[float], None]:
    """Wake a real sleep immediately when cancel is set; keep a test clock's sleep untouched."""
    if cancel is not None and sleep is time_module.sleep:
        event = cancel

        def _wait(seconds: float) -> None:
            event.wait(seconds)

        return _wait
    return sleep


def _offers(engine: Engine, state: OfferState, user_id: int, data_dir: Path) -> list[int]:
    with Session(engine) as session:
        return list(session.scalars(select(Offer.id).where(
            Offer.user_id == user_id, Offer.state == state, to_read(unread_statuses(data_dir))
        ).order_by(Offer.id)))  # fmt: skip
