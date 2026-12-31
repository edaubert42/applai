"""Service health computed from what applAI's database and environment already record."""

import json
import os
from collections import defaultdict
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from applai.agents import FailureKind
from applai.backup import BackupError, last_backup_at
from applai.chrome.extension import EXTENSION_DIR_VARIABLE, connected, extension_outdated
from applai.chrome.site_sessions import SITES, Known
from applai.control.silence import silent_sources
from applai.form.form_filler import AGENT as FORM_FILLER
from applai.form.form_filler import MOVED_ON
from applai.models import AgentRun, MailRead, Offer, OfferOrigin, OfferState, Scan, StateChange
from applai.offers.triage import AGENT as TRIAGE_AGENT
from applai.offers.triage import TRIAGE_MODEL
from applai.pipeline.scanner import Scanner
from applai.profile import ProfileError, load_profile
from applai.settings import SettingsError, extension_id
from applai.texts.cv_tailoring import REFUSED
from applai.texts.draft.checks import INVALID_CITATION
from applai.texts.form_reader import AGENT as FORM_READER
from applai.texts.form_reader import CHROME_NOT_CONNECTED, KEPT, TAB_UNUSABLE
from applai.texts.prep_sheet import SHEET_REFUSED
from applai.trace import INTERRUPTED, OK, RUNNING
from applai.training.agent import FEEDBACK_REFUSED
from applai.watch.account.linkedin_stop import WARNINGS, current_stop
from applai.watch.alerts import SOURCES
from applai.watch.details import api_failed, offer_removed, on_linkedin, read_by_extension
from applai.watch.linkedin import COMMAND_VARIABLE as LINKEDIN_VAR
from applai.watch.linkedin import LIMIT
from applai.watch.mail import CLIENT_ID_VARIABLE as MAIL_VAR
from applai.watch.mail import TOKEN_FILE
from applai.watch.notion import TOKEN_VARIABLE as NOTION_VAR
from applai.watch.notion import last_write_status
from applai.watch.scan import Clock, Watch

State = Literal["green", "orange", "red"]
# What to do about a service that is not green; the page words each one (settings.hint.<code>).
Hint = Literal[
    "set_extension_id",
    "reload_extension",
    "set_extension_dir",
    "open_site",
    "sign_in",
    "connect_linkedin",
    "check_linkedin",
    "linkedin_rate_limited",
    "linkedin_account_restricted",
    "linkedin_auth_required",
    "check_offer_pages",
    "ats_api",
    "ats_api_extension",
    "claude_login",
    "invalid_citation",
    "prep_sheet_refused",
    "training_feedback_refused",
    "reconnect_chrome",
    "mail_login",
    "scan_errors",
    "fix_profile",
    "backup_dir",
    "notion_token",
    "notion_access",
    "alert_silent",
]
_SITE_STATES = (OfferState.NEW, OfferState.DESCRIBED, OfferState.SCREENED_OUT, OfferState.TRIAGED)


class ServicesStatus(BaseModel):
    sites: list[dict[str, Any]]
    agents: list[dict[str, Any]]
    mailbox: list[dict[str, Any]]
    applai: list[dict[str, Any]]


type _Dt = datetime | None


def _iso(dt: _Dt) -> str | None:
    return dt.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if dt else None


def _row(
    id: str,
    state: State,
    at: _Dt = None,
    err: str | None = None,
    err_at: _Dt = None,
    hint: str | None = None,
    **kw: Any,
) -> dict[str, Any]:
    return {
        "id": id,
        "state": state,
        "last_at": _iso(at),
        "last_error": err,
        "last_error_at": _iso(err_at),
        "hint": hint,
        **kw,
    }


def _state(ok: _Dt, fail: _Dt, *, conn: bool = True, lost: bool = False) -> State:
    """Red while the last failure is newer than the last success; green once a success follows."""
    return "red" if not conn or lost or (fail and (not ok or fail > ok)) else "green"


def services_status(
    session: Session,
    uid: int,
    data_dir: Path,
    clock: Clock,
    asked: _Dt,
    scanner: Scanner | None,
    watch: Watch | None,
    sessions: Mapping[str, Known],
    ext_version: str | None = None,
    copy_error: str | None = None,
) -> ServicesStatus:
    """Compute the health of every service applAI depends on."""
    local_now = clock()
    now = local_now.astimezone(UTC).replace(tzinfo=None)
    q = select(Scan).where(Scan.user_id == uid)
    scans = list(session.scalars(q.order_by(Scan.started_at.desc(), Scan.id.desc()).limit(20)))
    return ServicesStatus(
        sites=_sites(session, uid, data_dir, local_now, asked, sessions, ext_version, copy_error),
        agents=_agents(session, uid, now),
        mailbox=[_mailbox(session, uid, data_dir, watch, scans)],
        applai=_applai(session, uid, data_dir, scanner, scans),
    )


@dataclass(frozen=True, slots=True)
class _OfferInfo:
    id: int
    url: str
    source: str | None
    state: str
    board: str | None
    detail_error: str | None
    detail_failed_at: datetime | None
    page_failed_at: datetime | None
    closed_checked_at: datetime | None
    by_extension: bool


@dataclass(frozen=True, slots=True)
class _RunInfo:
    id: int
    agent: str
    model: str
    started_at: datetime
    cost_usd: float | None
    outcome: str


def _site_health(
    offers: list[_OfferInfo],
    reads: dict[int, datetime],
    *,
    ext: bool,
    conn: bool = True,
    out: Collection[str] = (),  # signed-out sites: reads count, failures are their rows'
) -> tuple[State, datetime | None, datetime | None, str | None]:
    def fail_of(o: _OfferInfo) -> datetime | None:
        dates = (o.page_failed_at if ext else None, o.detail_failed_at)
        return max(filter(None, dates), default=None)

    # A closed check that read the page (no error left) is a read too.
    checks = [o.closed_checked_at for o in offers if o.closed_checked_at and not o.detail_error]
    read_at = max([*(reads[o.id] for o in offers if o.id in reads), *checks], default=None)
    # A removed page is the site's doing, the reading limit applAI's own: neither is a failure.
    offers = [o for o in offers if not offer_removed(o.detail_error) and o.detail_error != LIMIT]
    # A warning on the account is the LinkedIn row's alone: _sites shows its stop there.
    offers = [o for o in offers if o.detail_error not in WARNINGS.values() and o.source not in out]
    fail_at = max((w for o in offers if (w := fail_of(o))), default=None)
    active = [(w or datetime.min, o.detail_error) for o in offers if o.detail_error]
    msg = max(active, key=lambda x: x[0])[1] if active else None
    lost = any(o.detail_error and not fail_of(o) for o in offers)
    return _state(read_at, fail_at, conn=conn, lost=lost), read_at, fail_at, msg


def _sites(
    s: Session,
    uid: int,
    data_dir: Path,
    local_now: datetime,
    asked: datetime | None,
    sessions: Mapping[str, Known],
    ext_version: str | None = None,
    copy_error: str | None = None,
) -> list[dict[str, Any]]:
    raw_offers = s.execute(
        select(
            Offer.id,
            Offer.url,
            Offer.source,
            Offer.state,
            Offer.board,
            Offer.detail_error,
            Offer.detail_failed_at,
            Offer.page_failed_at,
            Offer.closed_checked_at,
        ).where(Offer.user_id == uid, Offer.origin != OfferOrigin.OLD_WORKFLOW)
    )
    offers = [
        _OfferInfo(
            id,
            url,
            source,
            state,
            board,
            detail_error,
            detail_failed_at,
            page_failed_at,
            closed_checked_at,
            read_by_extension(url),
        )
        for (
            id,
            url,
            source,
            state,
            board,
            detail_error,
            detail_failed_at,
            page_failed_at,
            closed_checked_at,
        ) in raw_offers
    ]
    sc = StateChange
    q_r = select(sc.offer_id, func.max(sc.changed_at)).where(
        sc.user_id == uid, sc.from_state == OfferState.NEW, sc.to_state == OfferState.DESCRIBED
    )
    reads = dict(s.execute(q_r.group_by(sc.offer_id)).all())
    ext_err, ext_id = _try(lambda: extension_id(data_dir), SettingsError)
    conn = ext_id is not None and connected(asked, local_now)
    out = [site for site, known in sessions.items() if not known.signed_in]
    est, eread, efail, emsg = _site_health(
        [o for o in offers if o.by_extension],
        reads,
        ext=True,
        conn=conn and not ext_err,
        out=out,
    )
    outdated = conn and extension_outdated(ext_version)
    if outdated and est == "green":
        est = "orange"
    ehint = ext_err or (
        None
        if est == "green"
        else "set_extension_id"
        if not ext_id
        else "set_extension_dir"
        if outdated and not os.environ.get(EXTENSION_DIR_VARIABLE)
        else "reload_extension"
        if not conn or outdated
        else "ats_api_extension"
        if api_failed(emsg)
        else "open_site"
    )
    rows = [
        _row("extension", est, eread, ext_err or copy_error or emsg, efail, ehint, connected=conn)
    ]
    by_src: dict[str, list[_OfferInfo]] = defaultdict(list)
    for o in offers:
        if o.source:
            by_src[o.source].append(o)
    known = list(dict.fromkeys(SOURCES.values()))
    li_set = bool(os.environ.get(LINKEDIN_VAR, "").strip())
    silent = silent_sources(s, uid)
    for src in dict.fromkeys([*known, *sorted(by_src), *out]):  # Glassdoor's only signed out
        items = by_src.get(src, [])
        read_there = src in ("alert_jobteaser", "glassdoor")
        is_ext = any(o.by_extension for o in items) if items else read_there
        is_li = any(on_linkedin(o.url) for o in items) if items else src == "alert_linkedin"
        how = "linkedin_reader" if is_li else "extension" if is_ext else "alert_email"
        s_conn = li_set if is_li else None
        st, read_at, fail_at, msg = _site_health(items, reads, ext=is_ext, conn=s_conn is not False)
        hint: str | None = _site_hint(st, is_ext, is_li, s_conn)
        if hint and api_failed(msg):  # retriage asks again, but not for what the extension reads
            again = any(api_failed(o.detail_error) and not o.by_extension for o in items)
            hint = "ats_api" if again else "ats_api_extension"
        counts = {str(x): sum(1 for o in items if o.state == x) for x in _SITE_STATES}
        boards = sorted({o.board for o in items if o.board}) if src == "alert_google" else []
        errs = sum(1 for o in items if o.detail_error is not None)
        kw: dict[str, Any] = {
            "how_read": how,
            "connected": s_conn,
            "boards": boards,
            "counts": counts,
        }
        if src == "alert_linkedin" and (stop := current_stop(s, uid)):
            st, msg, fail_at, hint = "red", stop.code, stop.stopped_at, stop.code
            kw["stop_id"] = stop.id  # the one « Reprendre » ends (applai.api.watch)
        if st == "green" and (last := silent.get(src)):  # a red row keeps its own hint
            st, msg, fail_at, hint = "orange", None, None, "alert_silent"
            kw["last_alert_at"] = _iso(last)  # what the click sends back (applai.api.control)
        row = _row(src, st, read_at, msg, fail_at, hint, **kw, error_count=errs)
        rows.append(_with_session(row, sessions.get(src)))
    return rows


def _with_session(row: dict[str, Any], known: Known | None) -> dict[str, Any]:
    """A site's row with its session in Chrome: a sign-out is the cause of what was not read there,
    so it takes the place of any other, except a stop of LinkedIn's account."""
    if known is None or "stop_id" in row:
        return row
    if known.signed_in:
        return row if row["connected"] is False else {**row, "connected": True}
    row.pop("last_alert_at", None)  # its alerts' silence too
    hint: Hint = "sign_in"
    out = {"state": "orange", "hint": hint, "last_error": None, "last_error_at": _iso(known.since)}
    return {**row, **out, "connected": False, "sign_in_url": SITES[row["id"]].sign_in}


def _site_hint(st: State, is_ext: bool, is_li: bool, conn: bool | None) -> Hint | None:
    if st == "green":
        return None
    if is_li:
        return "connect_linkedin" if not conn else "check_linkedin"
    if is_ext:
        return "open_site"
    return "check_offer_pages"


_AGENT_HINT: Hint = "claude_login"
_AGENT_HINTS: dict[str, Hint] = {
    INVALID_CITATION: "invalid_citation",
    SHEET_REFUSED: "prep_sheet_refused",
    FEEDBACK_REFUSED: "training_feedback_refused",
    CHROME_NOT_CONNECTED: "reconnect_chrome",
}
_NOT_ENDED = (RUNNING, INTERRUPTED, FailureKind.STOPPED)
# The agents that run in Chrome (ADR 0011): only their runs say whether it is connected.
_CHROME_AGENTS = (FORM_READER, FORM_FILLER)


# What the page held (no form, a sign-in, a captcha), or the candidate did (sent the application
# while the form_filler filled it), or Chrome kept its tab out of its group: the agent worked.
_PAGE_OUTCOMES = (*KEPT, "no_form", MOVED_ON, TAB_UNUSABLE)


def _worked(run: _RunInfo) -> bool:
    """The agent answered: a page's stop, or a run code refused a part of and kept the rest."""
    return run.outcome in _PAGE_OUTCOMES or run.outcome.startswith(f"{REFUSED}:")


# Claude's own limits: over once any agent's run succeeds after them.
_CLAUDE_WIDE = (FailureKind.RATE_LIMIT, FailureKind.OVERLOADED)


def _over(run: _RunInfo, any_ok: _Dt) -> bool:
    return run.outcome in _CLAUDE_WIDE and any_ok is not None and any_ok > run.started_at


def _agents(s: Session, uid: int, now: datetime) -> list[dict[str, Any]]:
    # None says anything of Claude's health: the run has not ended, applAI stopped, or the
    # candidate took the application over.
    q = select(
        AgentRun.id,
        AgentRun.agent,
        AgentRun.model,
        AgentRun.started_at,
        AgentRun.cost_usd,
        AgentRun.outcome,
    ).where(AgentRun.user_id == uid, AgentRun.outcome.not_in(_NOT_ENDED))
    by_agent: dict[str, list[_RunInfo]] = defaultdict(list)
    for row in s.execute(q.order_by(AgentRun.started_at.desc(), AgentRun.id.desc())):
        run = _RunInfo(*row)
        by_agent[run.agent].append(run)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    any_ok = max(
        (r.started_at for runs in by_agent.values() for r in runs if r.outcome == OK), default=None
    )
    rows: list[dict[str, Any]] = []
    for name in [TRIAGE_AGENT, *sorted(set(by_agent) - {TRIAGE_AGENT})]:
        runs = by_agent.get(name, [])
        # A Claude-wide failure that another agent's success followed is over.
        items = [r for r in runs if not _worked(r) and not _over(r, any_ok)]
        latest = items[0] if items else None
        last_ok = next((r.started_at for r in items if r.outcome == OK), None)
        fail = next((r for r in items if r.outcome != OK), None)
        fail_at = fail.started_at if fail else None
        st = _state(last_ok, fail_at, lost=latest is not None and latest.outcome != OK)
        cost = sum(r.cost_usd or 0.0 for r in runs if r.started_at >= day)
        err = fail.outcome if fail else None
        hint = None if st == "green" else _AGENT_HINTS.get(err or "", _AGENT_HINT)
        model = runs[0].model if runs else TRIAGE_MODEL
        rows.append(_row(name, st, last_ok, err, fail_at, hint, model=model, cost_today_usd=cost))
    return [*rows, *_claude_in_chrome(by_agent)]


def _claude_in_chrome(by_agent: dict[str, list[_RunInfo]]) -> list[dict[str, Any]]:
    """Its row once an agent ran in Chrome: broken from a run that reached no browser until the
    next run in Chrome that succeeds."""
    runs = sorted(
        (r for name in _CHROME_AGENTS for r in by_agent.get(name, [])),
        key=lambda r: (r.started_at, r.id),
        reverse=True,
    )
    if not runs:
        return []
    last_ok = next((r.started_at for r in runs if r.outcome == OK), None)
    fail_at = next((r.started_at for r in runs if r.outcome == CHROME_NOT_CONNECTED), None)
    broken = fail_at is not None and (last_ok is None or fail_at > last_ok)
    hint: Hint | None = "reconnect_chrome" if broken else None
    state: State = "red" if broken else "green"
    return [_row("claude_in_chrome", state, last_ok, None, fail_at if broken else None, hint)]


def _mailbox(
    s: Session, uid: int, data_dir: Path, watch: Watch | None, scans: list[Scan]
) -> dict[str, Any]:
    client_id = watch.ms_client_id if watch is not None else os.environ.get(MAIL_VAR)
    signed_in = bool(client_id) and _has_mail_account(data_dir)
    mine = MailRead.user_id == uid
    last_read = s.scalar(select(func.max(MailRead.read_at)).where(mine))
    last_ok = s.scalar(select(func.max(MailRead.read_at)).where(mine, MailRead.error.is_(None)))
    m_fail = s.execute(
        select(MailRead.read_at, MailRead.error)
        .where(mine, MailRead.error.is_not(None), MailRead.error != "")
        .order_by(MailRead.read_at.desc(), MailRead.id.desc())
        .limit(1)
    ).first()
    done = [sc for sc in scans if sc.finished_at]
    s_fail = next(
        ((sc.finished_at, "; ".join(e)) for sc in done if sc.finished_at and (e := _mail_errs(sc))),
        None,
    )
    pairs = [p for p in (m_fail, s_fail) if p and p[1]]
    fail_at, msg = max(pairs, key=lambda p: p[0]) if pairs else (None, None)
    if done and not _mail_errs(done[0]) and done[0].finished_at:
        last_ok = max(t for t in (last_ok, done[0].finished_at) if t is not None)
    st = _state(last_ok, fail_at, conn=signed_in)
    hint: Hint | None = None if signed_in and st == "green" else "mail_login"
    return _row("mailbox", st, last_read, msg, fail_at, hint, connected=signed_in)


def _applai(
    s: Session, uid: int, data_dir: Path, scanner: Scanner | None, scans: list[Scan]
) -> list[dict[str, Any]]:
    st = scanner.status() if scanner else None
    latest, running = scans[0] if scans else None, st.running if st else False
    crashed = latest is not None and latest.finished_at is None and not running
    ok_at = next((sc.finished_at for sc in scans if sc.finished_at and not sc.errors), None)
    failed = [
        sc for sc in scans if sc.errors or (not sc.finished_at and (not running or sc != latest))
    ]
    fail = failed[0] if failed else None
    fail_at = (fail.finished_at or fail.started_at) if fail else None
    scan_err = "Scan stopped early." if crashed else ("; ".join(fail.errors) if fail else None)
    scan_st = _state(ok_at, fail_at, lost=crashed or bool(latest and latest.errors))
    next_at = st.next_slot.astimezone(UTC).replace(tzinfo=None) if st and st.next_slot else None
    scan_at = (latest.finished_at or latest.started_at) if latest else None
    prof_err, _ = _try(lambda: load_profile(data_dir), ProfileError)
    bak_err, bak_at = _try(lambda: last_backup_at(data_dir), BackupError)
    bak_msg = bak_err or (None if bak_at else "No backup found.")
    tok = bool(os.environ.get(NOTION_VAR, "").strip())
    q_n = select(func.max(Offer.updated_at)).where(
        Offer.user_id == uid, Offer.origin == OfferOrigin.OLD_WORKFLOW
    )
    ws = last_write_status(data_dir)
    n_ok = max((t for t in (s.scalar(q_n), ws.last_ok_at) if t is not None), default=None)
    n_st = _state(n_ok, ws.last_error_at, conn=tok)
    s_hint: Hint | None = "scan_errors" if scan_st != "green" else None
    p_hint: Hint | None = "fix_profile" if prof_err else None
    b_hint: Hint | None = "backup_dir" if bak_msg else None
    n_hint: Hint | None = (
        "notion_token" if not tok else "notion_access" if n_st != "green" else None
    )
    return [
        _row("scan", scan_st, scan_at, scan_err, fail_at, s_hint, next_at=_iso(next_at)),
        _row("profile", "red" if prof_err else "green", None, prof_err, None, p_hint),
        _row("backup", "green" if not bak_msg else "red", bak_at, bak_msg, None, b_hint),
        _row("notion", n_st, n_ok, ws.last_error, ws.last_error_at, n_hint, connected=tok),
    ]


def _try[T](fn: Callable[[], T], exc: type[Exception]) -> tuple[str | None, T | None]:
    try:
        return None, fn()
    except exc as err:
        return str(err), None


def _has_mail_account(data_dir: Path) -> bool:
    try:
        raw: Any = json.loads((data_dir / TOKEN_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(raw, dict) and bool(cast(dict[str, Any], raw).get("Account"))


def _mail_errs(scan: Scan) -> list[str]:
    return [err for err in scan.errors if err.startswith(("Outlook ", "A job alert ", "A reply "))]
