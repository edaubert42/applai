"""Which offer sites Chrome is signed in to, as the extension's checks say (applai.api.sessions).

A page that needs a session redirects to the sign-in page when there is none, so the address a
check ends on tells; any other address, or none, leaves what was known. Every site is due when the
extension asks again after a silence and once per scan; one signed out, or whose check was not
answered, every RECHECK. LinkedIn is never due: the pages the extension reads there tell
(extension/background/reads.js). Kept in memory: a restart knows nothing, and checks again.
"""

import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import NamedTuple
from urllib.parse import urlsplit

from applai.chrome.extension import connected
from applai.watch import glassdoor, wttj
from applai.watch.details import on_linkedin

RECHECK = timedelta(minutes=5)
LINKEDIN = "alert_linkedin"
_LINKEDIN_SIGN_IN = re.compile(r"/(login(/[a-z]{2})?|uas/login|authwall)")  # as in reads.js


class Site(NamedTuple):
    page: str  # it needs a session
    sign_in: str  # where it lands without one


# By the id of their row in the services (applai.control.services).
SITES = {
    "alert_wttj": Site(f"{wttj.SITE}/fr/jobs-matches", f"{wttj.SITE}/fr/authenticate/signin"),
    "alert_jobteaser": Site(
        "https://www.jobteaser.com/fr/dashboard", "https://www.jobteaser.com/fr/users/sign_in"
    ),
    "alert_hellowork": Site(
        "https://www.hellowork.com/fr-fr/candidat/mon-profil.html",
        "https://www.hellowork.com/fr-fr/candidat/connexion-inscription.html",
    ),
    "glassdoor": Site(f"{glassdoor.SITE}/member/profile", f"{glassdoor.SITE}/member/profile/login"),
    LINKEDIN: Site("https://www.linkedin.com/jobs", "https://www.linkedin.com/login"),
}


def _signed_in(site: str, url: str | None) -> bool | None:
    """What the address a page ended on says; none: nothing."""
    at = re.split(r"[?#]", url or "")[0].rstrip("/")
    if site == LINKEDIN and on_linkedin(at):
        path = urlsplit(at).path
        return False if _LINKEDIN_SIGN_IN.fullmatch(path) else "/jobs/" in path or None
    return {SITES[site].page: True, SITES[site].sign_in: False}.get(at)


class Known(NamedTuple):
    signed_in: bool
    since: datetime


@dataclass
class _Check:
    due: bool = False
    asked_at: datetime | None = None
    started: int = 0  # the latest one answered, by Chrome's clock
    known: Known | None = None


class SiteSessions:
    """Locked: the extension's asks and answers come on several threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._checks = {site: _Check() for site in SITES}
        self._asked_at: datetime | None = None
        self._scan_id: int | None = None

    def to_check(self, scan_id: int | None, now: datetime) -> list[str]:
        """The sites the extension checks now, on its ask of each minute; scan_id: the last scan."""
        with self._lock:
            if scan_id != self._scan_id or not connected(self._asked_at, now):
                for check in self._checks.values():
                    check.due, check.asked_at = True, None
            self._scan_id, self._asked_at = scan_id, now
            sites = [
                site
                for site, check in self._checks.items()
                if site != LINKEDIN
                and (check.due or (check.known and not check.known.signed_in))
                and (check.asked_at is None or now - check.asked_at >= RECHECK)
            ]
            for site in sites:
                self._checks[site].asked_at = now
            return sites

    def answer(self, site: str, started: int, url: str | None, now: datetime) -> bool | None:
        """Keep what a check that began at started says, unless a later one answered already."""
        signed_in = _signed_in(site, url)
        with self._lock:
            check = self._checks[site]
            if started < check.started:
                return None
            check.started, check.due = started, False
            if signed_in is not None and (not check.known or check.known.signed_in != signed_in):
                check.known = Known(signed_in, now)
            return signed_in

    def known(self) -> dict[str, Known]:
        """What is known of each site, by its id."""
        with self._lock:
            return {site: check.known for site, check in self._checks.items() if check.known}
