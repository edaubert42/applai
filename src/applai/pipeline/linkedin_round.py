"""The round after a LinkedIn search: its new offers read, and triaged, within minutes.

Round.read() reads each offer from its public page, without the candidate's account
(applai.watch.page.linkedin_offer), MIN_INTERVAL apart, and triages it at once as a scan does. After
the first page LinkedIn refuses, this offer and the next ones go through the candidate's LinkedIn
MCP server, within its limits (applai.watch.linkedin): no public page is asked again before the
next search. A round and a scan may overlap: READING is held for each read, so an offer is read
once. A refused page is logged only, as the account then reads the offer; what fails after that is
kept on the last scan, and the next scan takes the offer.
"""

import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Offer, OfferState
from applai.orchestrator import TransitionError
from applai.pipeline.scan import Triaging, cancellable_sleep, ignore_service, scan_plain
from applai.pipeline.scan_reads import add_errors
from applai.profile import Profile
from applai.watch.account.linkedin_stop import without_ended
from applai.watch.details import describe_offer
from applai.watch.linkedin import MIN_INTERVAL, READING
from applai.watch.page.linkedin_offer import read_offer
from applai.watch.scan import SCAN_ERRORS_LOCK, Clock, Watch, read_linkedin, utc

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Round:
    """What a round reads with; cancel, when set, stops it after the current offer, the others
    staying new."""

    engine: Engine
    data_dir: Path
    watch: Watch
    clock: Clock
    cancel: threading.Event

    def read(self, profile: Profile, offer_ids: list[int]) -> None:
        """Read and triage the new offers of these ids, already screened."""
        errors: list[str] = []
        triage = Triaging(self.engine, self.watch.runner, profile, errors)
        sleep = cancellable_sleep(self.watch.sleep, self.cancel)
        try:
            refused = self._read_public(offer_ids, sleep, triage)
            if refused:
                read_linkedin(
                    self.engine,
                    self.data_dir,
                    LOCAL_USER_ID,
                    self.clock,
                    sleep,
                    None,
                    ignore_service,
                    self.cancel.is_set,
                    errors,
                    triage,
                    refused,
                )
        finally:
            with SCAN_ERRORS_LOCK, Session(self.engine) as session, session.begin():
                add_errors(session, without_ended(session, LOCAL_USER_ID, errors))

    def _read_public(
        self,
        offer_ids: list[int],
        sleep: Callable[[float], None],
        triage: Callable[[int], None],
    ) -> list[int]:
        """Read the offers from their public pages; the ids left from the first refusal on."""
        asked: datetime | None = None
        for at, offer_id in enumerate(offer_ids):
            wait = (asked + MIN_INTERVAL - self.clock()).total_seconds() if asked else 0.0
            if wait > 0:
                sleep(wait)
            if self.cancel.is_set():
                break
            with READING, Session(self.engine) as session:
                offer = session.get_one(Offer, offer_id)
                if offer.state != OfferState.NEW:  # a scan read it, or the candidate decided it
                    continue
                asked = self.clock()
                try:
                    html = read_offer(session, self.watch.http, offer, utc(asked))
                    describe_offer(session, offer, self.data_dir, self.watch.http, html)
                    session.commit()
                except TransitionError:  # the candidate decided it meanwhile: nothing is written
                    continue
                except Exception as error:
                    why = scan_plain(error)
                    log.warning(
                        "LinkedIn's public page of offer %s was not read: %s", offer_id, why
                    )
                    return offer_ids[at:]
                described = offer.state == OfferState.DESCRIBED  # else closed
            if described:
                triage(offer_id)
        return []
