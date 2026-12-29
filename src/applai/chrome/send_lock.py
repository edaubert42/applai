"""The send lock (ADR 0011), which keeps an agent's tab from sending before final validation.

A filling agent's hook (applai.chrome.hook) posts the tab its agent opened for an application;
the extension lists the tabs (GET /locks), locks each against sending and reports it set, or
failed: the lock then ends, the application shows fill_lock_failed in its state, and the hook
stops the agent. Each lock listed gives its application's allowed hosts, where lock.js lets a
« Postuler » link open the form. While form_reader or form_filler works in a copilot
application's tab (the route names the applications they run on), GET /locks says it is working
(the extension frames the tab) and gives its hosts (applai.chrome.settings.allowed_hosts); the
extension reports the tab leaving them as a failure with reason left_site, which ends the lock as
one failed, shows fill_tab_left, and keeps the tab for « Réessayer ». The next agent's tab
replaces the lock and clears the failure. A stored read ends its tab's lock too, outside
copilot. While the form_reader reads a form again, its tab is locked as a ReaderTab, beside the
last fill's lock, which stays: the tab final validation sends. Once the run ends, no longer
listed, the extension keeps it locked. Final validation lifts the lock: the tab is no longer
listed, and sends as any other; a validated form the agent is asked to fill again is locked
again, in its new tab.

In a copilot tab no agent works in, the lock cancels scripts only: the candidate's clicks pass
(ADR 0024). An agent that comes to it unsets the lock, and acts once the extension, which then lists
it as working, has locked the page against every click.

A report the lock refuses raises Refused, with the HTTP status the route answers.
"""

from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.chrome.extension import LockedTab
from applai.chrome.settings import allowed_hosts
from applai.models import LOCAL_USER_ID, Application, Offer
from applai.orchestrator import ENDED_STATES, ApplicationState

LOCK_FAILED = "fill_lock_failed"  # the extension could not lock the tab
TAB_LEFT = "fill_tab_left"  # copilot: the candidate's tab left its hosts while an agent worked

# Final validation lifts the lock (ADR 0011): the send path is then the extension's (ADR 0003).
_LIFTED = (ApplicationState.VALIDATED, *ENDED_STATES)


class Refused(Exception):
    """A report the lock refuses, with its reason; status is the HTTP answer's."""

    def __init__(self, status: int, reason: str) -> None:
        self.status = status
        super().__init__(reason)


class Lock(BaseModel):
    application_id: int
    tab_id: int
    set: bool  # the extension reported it set
    send: Literal["candidate"] | None = None  # copilot: the candidate sends in this tab
    group_tab_id: int | None = None  # blank tab of a copilot agent's group
    hosts: list[str] | None = None  # copilot, while an agent works in the tab: its allowed hosts
    # The application's allowed hosts, where a « Postuler » link may open the form (lock.js)
    allowed_hosts: list[str] | None = None
    working: Literal[True] | None = None  # copilot: an agent reads or fills in the tab
    copilot: Literal[True] | None = None  # the candidate's tab, not one in its agent's group


@dataclass
class ReaderTab:
    """The tab of the form_reader reading a form again, for its run alone."""

    tab_id: int | None = None  # none until its hook posts it, and once its lock failed
    status: Literal["pending", "set", "failed"] = "pending"


type ReaderTabs = dict[int, ReaderTab]  # by application, kept by the app (app.state.reader_tabs)


@dataclass
class GroupTab:
    """The blank tab of a copilot agent's group, as its hook reported it for this run."""

    tab_id: int
    taken: bool = False  # the extension was given it: it moves the candidate's tab there


type GroupTabs = dict[int, GroupTab]  # by application (app.state.copilot_group_tabs)


class LockSet(LockedTab):
    working: bool = False  # the extension locked it against every click: applAI said an agent works


class LockFailure(LockedTab):
    reason: Literal["left_site"] | None = None  # copilot: the tab left the lock's hosts


class LockStatus(BaseModel):
    status: Literal["pending", "set", "failed", "lifted"]
    tab_id: int | None
    group_taken: Literal[True] | None = None  # copilot: the extension was given the agent's group
    working: Literal[True] | None = None  # an agent reads or fills the form now, in tab_id
    # Lifted and sent or dropped: the extension closes the tab, if still on these hosts.
    ended: Literal[True] | None = None
    hosts: list[str] | None = None


def _lifted(app: Application) -> bool:
    """Whether final validation lifted the application's lock; a validated form the agent is
    asked to fill again is locked again, in its new tab (applai.form.form_filler)."""
    again = app.fill_again_at is not None
    return app.state in _LIFTED and not (app.state == ApplicationState.VALIDATED and again)


def _locked(session: Session, application_id: int, tab_id: int | None = None) -> Application:
    """The application, below final validation, and locking tab_id when it is given."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != LOCAL_USER_ID:
        raise Refused(404, "no such application")
    if _lifted(app):
        raise Refused(409, f"Application {application_id} is past final validation.")
    if tab_id is not None and app.lock_tab != tab_id:
        raise Refused(409, f"Tab {tab_id} is not application {application_id}'s lock.")
    return app


def _send_mode(app: Application) -> Literal["candidate"] | None:
    ready = app.state == ApplicationState.FILLED or app.copilot_by_hand_at is not None
    return "candidate" if app.copilot_at and app.fill_again_at is None and ready else None


def _working(app: Application, working: Collection[int]) -> bool:
    """Whether an agent works in the copilot application's locked tab: it runs on one of the
    applications in working."""
    in_tab = app.copilot_tab_id is not None and app.lock_tab == app.copilot_tab_id
    return in_tab and app.id in working


def _in_its_tab(app: Application, working: Collection[int]) -> bool:
    """Whether the agent running on the application (working) is in its locked tab: the tab of
    the fill before, locked before the candidate asked to fill again, is not the agent's."""
    if app.id not in working or app.lock_tab is None:
        return False
    asked, locked = app.fill_again_at, app.lock_set_at
    return _working(app, working) or asked is None or locked is None or locked > asked


def _hosts(session: Session, app: Application, working: Collection[int]) -> list[str] | None:
    """The hosts the agent working in a copilot application's tab may be on, else None."""
    if not _working(app, working):
        return None
    try:
        return allowed_hosts(app.form_url, session.get_one(Offer, app.offer_id).url, True)
    except ValueError:  # no hook ran with them either
        return None


def _allowed_hosts(session: Session, app: Application) -> list[str] | None:
    """The hosts the application's agents are held to (applai.chrome.hook), else None."""
    try:
        offer_url = session.get_one(Offer, app.offer_id).url
        return allowed_hosts(app.form_url, offer_url, app.copilot_at is not None)
    except ValueError:  # a URL that is not a web page's: no host
        return None


def _take(group: GroupTab | None) -> int | None:
    if group is None:
        return None
    group.taken = True
    return group.tab_id


def locks(
    session: Session, group_tabs: GroupTabs, working: Collection[int], readers: ReaderTabs
) -> list[Lock]:
    """The agents' tabs the extension locks against sending, below final validation, then those
    of readers. group_tabs: the blank tab of each copilot agent's group, taken once listed here;
    working: the applications an agent that works in a copilot tab runs on."""
    tabs = {i: tab for i, tab in list(readers.items()) if tab.tab_id is not None}
    again = session.scalars(select(Application).where(Application.id.in_(list(tabs))))
    rows = session.scalars(
        select(Application)
        .where(Application.user_id == LOCAL_USER_ID, Application.lock_tab.is_not(None))
        .order_by(Application.id)
    )
    return [
        Lock(
            application_id=a.id,
            tab_id=a.lock_tab,
            set=a.lock_set_at is not None,
            send=_send_mode(a),
            group_tab_id=_take(group_tabs.get(a.id)) if a.copilot_tab_id is not None else None,
            hosts=_hosts(session, a, working),
            allowed_hosts=_allowed_hosts(session, a),
            working=_working(a, working) or None,
            copilot=a.copilot_at is not None or None,
        )
        for a in rows
        if a.lock_tab is not None and not _lifted(a)
    ] + [
        Lock(
            application_id=a.id,
            tab_id=tab_id,
            set=tabs[a.id].status == "set",
            allowed_hosts=_allowed_hosts(session, a),
        )
        for a in again
        if (tab_id := tabs[a.id].tab_id) is not None and not _lifted(a)
    ]


def status(
    session: Session,
    application_id: int,
    readers: ReaderTabs,
    group_tabs: GroupTabs,
    working: Collection[int],
) -> LockStatus:
    """Whether the tab its agent works in is locked yet (group_taken: the extension was given its
    copilot agent's group too), its lock failed, or final validation lifted it, tab_id then the
    tab it sends in; once sent or dropped, ended, with the hosts its agents were held to (none
    when its URL is not a web page's). working: the applications an agent reads or fills now."""
    app = session.get(Application, application_id)
    if app is None or app.user_id != LOCAL_USER_ID:
        raise Refused(404, "no such application")
    if app.state in ENDED_STATES:  # the extension closes the tab
        hosts = _allowed_hosts(session, app) or []
        return LockStatus(status="lifted", tab_id=None, ended=True, hosts=hosts)
    if _lifted(app):
        return LockStatus(status="lifted", tab_id=app.send_tab)
    if reader := readers.get(application_id):
        return LockStatus(status=reader.status, tab_id=reader.tab_id, working=True)
    if app.fill_error in (LOCK_FAILED, TAB_LEFT):
        failed = LockStatus(status="failed", tab_id=None)
        if app.copilot_at is not None and app.id in working:  # its next call stops it: not yet
            failed.working = True
        return failed
    status = "set" if app.lock_set_at is not None else "pending"
    lock = LockStatus(status=status, tab_id=app.lock_tab)
    if _in_its_tab(app, working):
        lock.working = True
    if (group := group_tabs.get(application_id)) is not None and group.taken:
        lock.group_taken = True
    return lock


def assign_tab(app: Application, tab_id: int) -> None:
    """Lock tab_id for the application: it replaces an earlier tab (keeping lock_set_at when the
    same tab stays locked), and clears an earlier lock's failure."""
    if app.lock_tab != tab_id:
        app.lock_tab, app.lock_set_at = tab_id, None
    if app.fill_error in (LOCK_FAILED, TAB_LEFT):
        app.fill_error = None


def lock_tab(session: Session, application_id: int, tab_id: int, readers: ReaderTabs) -> None:
    """The hook's report of the tab its agent works in, below final validation: the reader's
    while it reads the form again (no fill runs then); a copilot application's must be its
    copilot tab, open to their clicks until now (ADR 0024): locked anew before the agent acts."""
    app = _locked(session, application_id)
    if reader := readers.get(application_id):
        reader.tab_id, reader.status = tab_id, "pending"
        app.read_tab = tab_id
        return
    if app.copilot_at is not None and app.copilot_tab_id != tab_id:
        raise Refused(409, f"Tab {tab_id} is not application {application_id}'s copilot tab.")
    assign_tab(app, tab_id)
    if app.copilot_at is not None:
        app.lock_set_at = None


def lock_group(session: Session, application_id: int) -> None:
    """Check the hook's report of the blank tab in a copilot agent's group: the application is
    below final validation and has a copilot tab."""
    if _locked(session, application_id).copilot_tab_id is None:
        raise Refused(409, f"Application {application_id} has no copilot tab.")


def _reader(readers: ReaderTabs, application_id: int, tab_id: int) -> ReaderTab | None:
    """The reader's tab of the application, when tab_id is that one."""
    reader = readers.get(application_id)
    return reader if reader is not None and reader.tab_id == tab_id else None


def lock_set(
    session: Session, application_id: int, tab_id: int, now: datetime, readers: ReaderTabs
) -> None:
    """The extension guards the application's locked tab; the first report's time stays."""
    if reader := _reader(readers, application_id, tab_id):
        reader.status = "set"
        return
    app = _locked(session, application_id, tab_id)
    app.lock_set_at = app.lock_set_at or now


def set_too_early(
    session: Session, application_id: int, body: LockSet, working: Collection[int]
) -> bool:
    """Whether a report of the lock set is of before the agent that works in a copilot tab: the
    tab still let the candidate's clicks through then (ADR 0024). The next sync's counts."""
    app = session.get(Application, application_id)
    return app is not None and _working(app, working) and not body.working


def lock_failed(
    session: Session,
    application_id: int,
    failure: LockFailure,
    working: Collection[int],
    readers: ReaderTabs,
) -> None:
    """End the lock of the application's locked tab, the failure shown on the application; the
    state stays. left_site: a copilot tab an agent works in left its hosts (409 otherwise); it
    ends the same, and the tab is kept. A copilot tab that failed otherwise is gone; a form not
    read yet then shows its reader failed. The tab of a form read again stops its reader alone."""
    if reader := _reader(readers, application_id, failure.tab_id):
        reader.tab_id, reader.status = None, "failed"
        return
    app = _locked(session, application_id, failure.tab_id)
    left = failure.reason == "left_site"
    if left and not _working(app, working):
        raise Refused(409, f"No agent works in application {application_id}'s tab.")
    app.lock_tab = app.lock_set_at = None
    app.fill_error = TAB_LEFT if left else LOCK_FAILED
    closed = not left and app.copilot_at is not None and app.copilot_tab_id == failure.tab_id
    if closed:
        app.copilot_tab_id = None
    if (left or closed) and app.state == ApplicationState.CREATED:
        app.form_agent_error = app.form_agent_error or "form_agent_failed"
