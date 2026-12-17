"""Offers handled by the old workflow, read from its Notion database (ADR 0006).

sync_notion() reads every row of the database notion.yaml names and keeps one offer per
row, keyed by its URL, with origin old_workflow and the row's Notion status copied as
text. Read only. It creates no application and changes no state: it never calls move(),
so the gates stay the candidate's (ADR 0003). An offer applAI found itself keeps its
origin; only its title and company follow Notion. record_sent() writes a sent application
back to Notion, updating the matching offer row (by URL, or by company and role) or creating one;
write_refusal_in_background() sets that row's status to a refusal's, or back to sent_status.

notion.yaml, in the data directory:

    database_id: <the Notion database's id>
    properties:          # the names of the database's properties
      url: <a url, title or rich text property>
      title: <...>
      company: <...>
      status: <a status or select property>
      sent_date: <a date property>  # optional
      cover_letter: <a checkbox property>  # optional: checked when a letter went with the form
    sent_status: Candidature envoyée  # optional
    refused_status: Refus  # optional: a refused application's, never overwritten by sent_status
    keep_statuses: [Refusée, Entretien]  # optional: statuses never overwritten by sent_status

Errors name the file, the variable, the row's position or Notion's HTTP status, never a
value: rows and properties are the candidate's data (ADR 0001), and the token is a secret.
"""

import json
import os
import re
import threading
import unicodedata
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Annotated, Any, cast
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.form.review_form import holds, merged_fields
from applai.models import LOCAL_USER_ID, Application, Offer, OfferOrigin, StateChange
from applai.orchestrator import SENT_STATES, ApplicationState
from applai.profile import DATA_DIR_VARIABLE
from applai.text import without_gender_marker
from applai.watch.ats import workday_offer
from applai.watch.details import IMAGE_TYPES, LOGOS_DIR, cached_logo, on_jobteaser, on_linkedin
from applai.watch.mail import same_offer as same_company_and_title

TOKEN_VARIABLE = "APPLAI_NOTION_TOKEN"
CONFIG_FILE = "notion.yaml"
NOTION_API = "https://api.notion.com"
NOTION_VERSION = "2022-06-28"  # databases are queried by id, without data sources
SENT_STATUS = "Candidature envoyée"
REFUSED_STATUS = "Refus"
TIMEOUT_SECONDS = 30
_FOUND_BY_APPLAI = "an offer applAI found itself; only its title and company follow Notion"
_PAGE_ID = re.compile(r"^[0-9A-Za-z_-]+$")
_LINKEDIN_JOB = re.compile(r"^/(?:comm/)?jobs/view/(?:[^/]+-)?(\d+)/?$")
_JOBTEASER_OFFER = re.compile(
    r"/job-offers/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE
)
_LOGO_TYPES = {suffix: kind for kind, suffix in reversed(IMAGE_TYPES.items())} | {
    ".ico": "image/vnd.microsoft.icon"  # Notion refuses image/x-icon
}
_LEGAL_SUFFIXES = frozenset({"sas", "sa", "sarl", "inc", "ltd", "gmbh"})
_PAREN = re.compile(r"\(([^)]*)\)")
_DOT_ABBREV = re.compile(r"\b([a-z])\.(?=[a-z]\b)")
_GENDER_MARKER = re.compile(r"\b(?:h|f|m)(?:\s*[/\-]\s*(?:h|f|m|x)){1,2}\b")
_SYNC_FAILED = "Notion n'a pas pu être lu. Nouvel essai au prochain scan."
_AMBIGUOUS_MATCH = "several Notion rows match this offer"


class NotionError(Exception):
    """A sync or write that cannot run. The message never holds a Notion value or token."""


class _Config(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Properties(_Config):
    url: str
    title: str
    company: str
    status: str
    sent_date: Annotated[str, Field(min_length=1)] | None = None
    cover_letter: Annotated[str, Field(min_length=1)] | None = None


class NotionConfig(_Config):
    # Hex digits and dashes only: the id goes into the query's URL path.
    database_id: Annotated[str, Field(pattern=r"^[0-9a-fA-F-]{32,36}$")]
    properties: Properties
    sent_status: Annotated[str, Field(min_length=1)] = SENT_STATUS
    refused_status: Annotated[str, Field(min_length=1)] = REFUSED_STATUS
    keep_statuses: tuple[Annotated[str, Field(min_length=1)], ...] = ()


@dataclass(frozen=True)
class SyncReport:
    created: int
    updated: int
    unchanged: int
    errors: tuple[str, ...]  # one per row left out or not fully followed, by its position


@dataclass(frozen=True)
class WriteStatus:
    last_ok_at: datetime | None = None
    last_error: str | None = None
    last_error_at: datetime | None = None


_write_lock = threading.Lock()
_write_status: dict[Path, WriteStatus] = {}
_refusal_lock = threading.Lock()  # a refusal's write and its undo's run one after the other


def last_write_status(data_dir: Path) -> WriteStatus:
    """The latest background Notion write outcome for data_dir, if any."""
    with _write_lock:
        return _write_status.get(Path(data_dir).resolve(), WriteStatus())


@dataclass(frozen=True)
class _Row:
    position: int  # 1-based, across pages
    url: str
    title: str
    company: str
    status: str | None


def sync_notion(
    session: Session, data_dir: Path | str | None = None, *, base_url: str = NOTION_API
) -> SyncReport:
    """Bring the local candidate's offers in line with Notion, in session, without committing.

    data_dir defaults to the directory APPLAI_DATA_DIR names. Every page is read before
    anything is written, so a failed request writes nothing.
    """
    token = os.environ.get(TOKEN_VARIABLE) or _missing_token()
    config = load_config(data_dir)
    rows, errors = _rows(_pages(config, token, base_url), config.properties)

    offers = list(session.scalars(select(Offer).where(Offer.user_id == LOCAL_USER_ID)))
    created = updated = unchanged = 0
    for row in rows:
        matches = _matches(row, offers)
        if len(matches) > 1:
            errors.append((row.position, _AMBIGUOUS_MATCH))
            continue
        offer = matches[0] if matches else None
        if offer is None:
            session.add(
                Offer(
                    user_id=LOCAL_USER_ID,
                    url=row.url,
                    title=row.title,
                    company=row.company,
                    origin=OfferOrigin.OLD_WORKFLOW,
                    notion_status=row.status,
                )
            )
            created += 1
            continue
        followed: dict[str, str | None] = {"title": row.title, "company": row.company}
        if offer.origin == OfferOrigin.OLD_WORKFLOW:
            followed["notion_status"] = row.status
        else:
            errors.append((row.position, _FOUND_BY_APPLAI))
        changed = {name: value for name, value in followed.items() if getattr(offer, name) != value}
        for name, value in changed.items():
            setattr(offer, name, value)
        updated, unchanged = (updated + 1, unchanged) if changed else (updated, unchanged + 1)
    session.flush()
    report = tuple(f"row {position}: {problem}" for position, problem in sorted(errors))
    return SyncReport(created, updated, unchanged, report)


def _matches(row: _Row, offers: list[Offer]) -> list[Offer]:
    """The offers a row stands for: its exact URL, else the same offer by URL, else the same
    company and title. Only offers already there: two rows never merge into one new offer."""
    for found in (
        [o for o in offers if o.url == row.url],
        [o for o in offers if same_offer(o.url, row.url)],
        [o for o in offers if _same_title(o, row)],
    ):
        if found:
            return found
    return []


def _same_title(offer: Offer, row: _Row) -> bool:
    key = same_company_and_title(row.company, row.title)
    return key is not None and key == same_company_and_title(offer.company, offer.title)


def load_config(data_dir: Path | str | None = None) -> NotionConfig:
    """Read notion.yaml in data_dir, by default the directory APPLAI_DATA_DIR names."""
    if data_dir is None:
        data_dir = os.environ.get(DATA_DIR_VARIABLE) or _missing_data_dir()
    path = Path(data_dir) / CONFIG_FILE
    try:
        content = yaml.safe_load(path.read_bytes())
    except OSError as error:
        raise NotionError(f"{path}: cannot be read ({error.strerror})") from None
    except yaml.YAMLError:
        raise NotionError(f"{path}: not valid YAML") from None
    try:
        return NotionConfig.model_validate(content)
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in detail['loc']) or 'the file'}: {detail['msg']}"
            for detail in error.errors()
        ]
    # Outside the except clause, so the ValidationError, which quotes values, is not chained.
    raise NotionError("\n  ".join([f"{path}: refused", *problems]))


def applied_statuses(data_dir: Path | str) -> tuple[str, ...]:
    """The Notion statuses that say the candidate applied: sent, refused and keep statuses.

    Without a readable notion.yaml, the default sent_status: the sync reports the file's
    error where the candidate sees it, and the list that asks must still show.
    """
    try:
        cfg = load_config(data_dir)
    except NotionError:
        return (SENT_STATUS, REFUSED_STATUS)
    return (cfg.sent_status, cfg.refused_status, *cfg.keep_statuses)


def _missing_token() -> str:
    raise NotionError(f"{TOKEN_VARIABLE} is not set: set it to the Notion integration's token.")


def _missing_data_dir() -> str:
    raise NotionError(
        f"{DATA_DIR_VARIABLE} is not set: set it to the candidate's data directory,"
        " or pass that directory to sync_notion()."
    )


def _set_write_status(data_dir: Path, *, ok: bool, error: str | None = None) -> None:
    now, key = datetime.now(UTC).replace(tzinfo=None), Path(data_dir).resolve()
    with _write_lock:
        p = _write_status.get(key, WriteStatus())
        _write_status[key] = (
            WriteStatus(now, None, p.last_error_at) if ok else WriteStatus(p.last_ok_at, error, now)
        )


def sync_for_scan(engine: Engine, data_dir: Path) -> None:
    """Read the Notion database into the offers, committed at once; never raises.

    A quiet no-op without APPLAI_NOTION_TOKEN or notion.yaml. A failure writes nothing and is
    recorded, in French, in the Notion row of the services list; the next scan tries again.
    """
    if (
        not os.environ.get(TOKEN_VARIABLE, "").strip()
        or not (Path(data_dir) / CONFIG_FILE).is_file()
    ):
        return
    try:
        with Session(engine) as session:
            sync_notion(session, data_dir, base_url=NOTION_API)
            session.commit()
    except Exception:  # NotionError or a database error: either way nothing was committed
        ok = False
    else:
        ok = True
    # A read never hides or replaces the error of a failed write: only its own error is its to set
    if last_write_status(data_dir).last_error not in (None, _SYNC_FAILED):
        return
    _set_write_status(data_dir, ok=ok, error=None if ok else _SYNC_FAILED)


def record_sent(
    data_dir: Path,
    title: str,
    company: str,
    url: str,
    *,
    sent_on: date | None = None,
    logo: str | None = None,
    base_url: str | None = None,
) -> None:
    """Record a sent application in Notion by URL; quiet no-op when unconfigured."""
    _write_sent(data_dir, title, company, url, sent_on=sent_on, logo=logo, base_url=base_url)


def write_sent_in_background(
    database: Engine, data_dir: Path, application_id: int, *, base_url: str | None = None
) -> None:
    """Write a sent application to Notion in the background; never raises or rolls back."""
    try:
        with Session(database) as session:
            app = session.get(Application, application_id)
            offer = session.get(Offer, app.offer_id) if app else None
            if app is None or offer is None:
                return
            sent_at = session.scalar(
                select(StateChange.changed_at)
                .where(StateChange.application_id == application_id, StateChange.to_state == "sent")
                .order_by(StateChange.id.desc())
                .limit(1)
            )
            title, company, url = offer.title, offer.company, offer.url
            logo = offer.logo or cached_logo(company, Path(data_dir) / LOGOS_DIR)
            fields = merged_fields(app.fields_to_fill, app.filled_fields, app.fill_plan)
            letter = any("cover_letter" in f.slots and holds(f, "cover_letter") for f in fields)
        sent_on = (
            sent_at.replace(tzinfo=UTC).astimezone().date()
            if sent_at is not None
            else datetime.now().astimezone().date()
        )
        wrote = _write_sent(
            data_dir, title, company, url, sent_on=sent_on, logo=logo, base_url=base_url,
            cover_letter=letter,
        )  # fmt: skip
    except Exception as err:
        _write_failed(data_dir, err)
        return
    if wrote:
        _set_write_status(data_dir, ok=True)


def _write_failed(data_dir: Path, err: Exception) -> None:
    name = type(err).__name__
    msg = str(err) if isinstance(err, NotionError) else f"Notion write failed: {name}"
    _set_write_status(data_dir, ok=False, error=msg)


def write_refusal_in_background(
    database: Engine, data_dir: Path, application_id: int, *, base_url: str | None = None
) -> None:
    """Give the application's Notion row the status its state has now: refused_status when
    refused, sent_status when sent (the undo). No matching row: nothing is written, no row is
    created. One write at a time, each reading the state as it starts, so a refusal and its undo
    leave the status of the later one. Never raises or rolls back."""
    try:
        with _refusal_lock:
            with Session(database) as session:
                app = session.get(Application, application_id)
                offer = session.get(Offer, app.offer_id) if app else None
                if app is None or offer is None or app.state not in SENT_STATES:
                    return
                refused = app.state == ApplicationState.REFUSED
                title, company, url = offer.title, offer.company, offer.url
            wrote = _write_answer(data_dir, title, company, url, refused, base_url)
    except Exception as err:
        _write_failed(data_dir, err)
        return
    if wrote:
        _set_write_status(data_dir, ok=True)


def _write_answer(
    data_dir: Path, title: str, company: str, url: str, refused: bool, base_url: str | None
) -> bool:
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token or not (Path(data_dir) / CONFIG_FILE).is_file():
        return False
    cfg = load_config(data_dir)
    root, n = (base_url or NOTION_API).rstrip("/"), cfg.properties
    page = _find_existing(root, cfg, token, url, company, title)
    if page is not None:
        status = cfg.refused_status if refused else cfg.sent_status
        body = {"properties": {n.status: {_status_kind(page, n.status): {"name": status}}}}
        _request("PATCH", f"{root}/v1/pages/{_page_id(page)}", token, body, "write")
    return True


def _page_id(page: dict[str, Any]) -> str:
    pid = page.get("id")
    if not isinstance(pid, str) or not _PAGE_ID.fullmatch(pid):
        raise NotionError("Notion answered with a page without a valid id.")
    return pid


def _prop_type(container: dict[str, Any], name: str) -> str | None:
    prop = cast(dict[str, Any], container.get("properties") or {}).get(name)
    ptype = cast(dict[str, Any], prop).get("type") if isinstance(prop, dict) else None
    return ptype if isinstance(ptype, str) else None


def _status_kind(container: dict[str, Any], name: str) -> str:
    return "select" if _prop_type(container, name) == "select" else "status"


def _has_date(page: dict[str, Any], name: str) -> bool:
    prop = cast(dict[str, Any], page.get("properties") or {}).get(name)
    value = cast(dict[str, Any], prop).get("date") if isinstance(prop, dict) else None
    return isinstance(value, dict) and bool(cast(dict[str, Any], value).get("start"))


def _linkedin_job_id(url: str) -> str | None:
    if not on_linkedin(url):
        return None
    match = _LINKEDIN_JOB.match(urlsplit(url).path)
    return match.group(1) if match else None


def _jobteaser_offer(url: str) -> str | None:
    match = _JOBTEASER_OFFER.search(urlsplit(url).path) if on_jobteaser(url) else None
    return match.group(1).lower() if match else None


def _form_key(url: str) -> tuple[str, str, int | None, str, str]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or {"http": 80, "https": 443}.get(scheme)
    return (scheme, (parts.hostname or "").lower(), port, parts.path.rstrip("/"), parts.query)


def same_form_url(a: str, b: str) -> bool:
    """Whether two URLs are the same form: same origin, path and query, as the extension's
    sendForms (extension/background.js) matches a tab; host case and default port do not matter."""
    try:
        return _form_key(a) == _form_key(b)
    except ValueError:
        return a == b


def same_offer(a: str, b: str) -> bool:
    """Whether two URLs are one offer: the same LinkedIn job id, the same JobTeaser offer uuid
    on any subdomain, the same Workday host and requisition id (watch.ats), else the same origin,
    path and query (same_form_url)."""
    li_a, li_b = _linkedin_job_id(a), _linkedin_job_id(b)
    if li_a is not None or li_b is not None:
        return li_a is not None and li_a == li_b
    jt_a, jt_b = _jobteaser_offer(a), _jobteaser_offer(b)
    if jt_a is not None and jt_b is not None:
        return jt_a == jt_b
    wd_a, wd_b = workday_offer(a), workday_offer(b)
    if wd_a is not None and wd_b is not None:
        return wd_a == wd_b
    return same_form_url(a, b)


def offer_at(
    session: Session, user_id: int, url: str, other_than: int | None = None
) -> Offer | None:
    """The user's oldest offer that is the offer at url (same_offer), the exact URL first, or
    None; other_than: an offer id to leave out."""
    mine = [Offer.user_id == user_id, Offer.id != other_than]
    if exact := session.scalar(select(Offer).where(*mine, Offer.url == url).order_by(Offer.id)):
        return exact
    rows = session.execute(select(Offer.id, Offer.url).where(*mine).order_by(Offer.id))
    found = next((offer_id for offer_id, known in rows if same_offer(known, url)), None)
    return session.get(Offer, found) if found is not None else None


def _prop_text(page: dict[str, Any], name: str) -> str | None:
    prop = cast(dict[str, Any], page.get("properties") or {}).get(name)
    return _text(cast(dict[str, Any], prop)) if isinstance(prop, dict) else None


def _plain(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    ).lower()


def _norm_company(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", _DOT_ABBREV.sub(r"\1", _plain(text)))
    while words and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def company_names(company: str) -> set[str]:
    """The folded names a company goes by: two companies are the same when these meet."""
    names: set[str] = set()
    if outer := _norm_company(_PAREN.sub(" ", company)):
        names.add(outer)
    for inner in _PAREN.findall(company):
        if norm := _norm_company(inner):
            names.add(norm)
        if ":" in inner and (after := _norm_company(inner.rsplit(":", 1)[1])):
            names.add(after)
    return names


def _role_words(role: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _GENDER_MARKER.sub(" ", _plain(role))))


def _same_company_and_role(
    row_company: str | None, row_title: str | None, company: str, title: str
) -> bool:
    if not row_company or not row_title:
        return False
    if not (company_names(row_company) & company_names(company)):
        return False
    ra, rb = _role_words(row_title), _role_words(title)
    return bool(ra and rb) and (ra <= rb or rb <= ra)


def _find_existing(
    root: str, cfg: NotionConfig, token: str, url: str, company: str, title: str
) -> dict[str, Any] | None:
    n = cfg.properties
    pages = _pages(cfg, token, root)
    matches = [p for p in pages if (row_url := _prop_text(p, n.url)) and same_offer(row_url, url)]
    if not matches:
        matches = [
            p
            for p in pages
            if _same_company_and_role(
                _prop_text(p, n.company), _prop_text(p, n.title), company, title
            )
        ]
    if len(matches) > 1:
        raise NotionError(_AMBIGUOUS_MATCH)
    return matches[0] if matches else None


def _logo_file(data_dir: Path, logo: str | None) -> tuple[Path, str] | None:
    if not logo:
        return None
    logos = (Path(data_dir) / LOGOS_DIR).resolve()
    try:
        path = (logos / logo).resolve()
        is_logo = path.parent == logos and path.is_file()
    except (OSError, ValueError):
        return None
    kind = _LOGO_TYPES.get(path.suffix.lower())
    return (path, kind) if is_logo and kind is not None else None


def _upload_logo(root: str, token: str, path: Path, content_type: str) -> dict[str, Any]:
    try:
        payload = path.read_bytes()
    except OSError:
        raise NotionError("Notion logo upload failed: cannot read file.") from None
    created = _request(
        "POST",
        f"{root}/v1/file_uploads",
        token,
        {"filename": path.name, "content_type": content_type},
        "logo upload",
    )
    uid = created.get("id")
    if not isinstance(uid, str) or not _PAGE_ID.fullmatch(uid):
        raise NotionError("Notion answered with a file upload without a valid id.")
    boundary = f"applai-{uuid.uuid4().hex}"
    body = (
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
        + payload
        + f"\r\n--{boundary}--\r\n".encode()
    )
    _request_raw(
        "POST",
        f"{root}/v1/file_uploads/{uid}/send",
        token,
        body,
        f"multipart/form-data; boundary={boundary}",
        "logo upload",
    )
    return {"type": "file_upload", "file_upload": {"id": uid}}


def _try_upload_logo(
    root: str, token: str, data_dir: Path, logo: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    file_info = _logo_file(data_dir, logo)
    if file_info is None:
        return None, None
    try:
        return _upload_logo(root, token, *file_info), None
    except NotionError as err:
        return None, str(err)


def _write_prop(db: dict[str, Any], name: str, value: str, default: str) -> dict[str, Any]:
    kind = _prop_type(db, name) or default
    if kind == "url":
        return {"url": value}
    if kind == "select":
        return {"select": {"name": value}}
    key = "title" if kind == "title" else "rich_text"
    return {key: [{"text": {"content": value}}]}


def _write_sent(
    data_dir: Path,
    title: str,
    company: str,
    url: str,
    *,
    sent_on: date | None = None,
    logo: str | None = None,
    base_url: str | None = None,
    cover_letter: bool = False,
) -> bool:
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token or not (Path(data_dir) / CONFIG_FILE).is_file():
        return False
    cfg = load_config(data_dir)
    root, n = (base_url or NOTION_API).rstrip("/"), cfg.properties
    day = (sent_on or datetime.now().astimezone().date()).isoformat()
    page = _find_existing(root, cfg, token, url, company, title)
    if page is not None:
        pid = _page_id(page)
        props: dict[str, Any] = {}
        current_status = _prop_text(page, n.status)
        if current_status not in (*cfg.keep_statuses, cfg.refused_status):
            props[n.status] = {_status_kind(page, n.status): {"name": cfg.sent_status}}
        if n.sent_date and not _has_date(page, n.sent_date):
            props[n.sent_date] = {"date": {"start": day}}
        icon, logo_error = (
            _try_upload_logo(root, token, data_dir, logo) if not page.get("icon") else (None, None)
        )
        body: dict[str, Any] = {}
        if props:
            body["properties"] = props
        if icon is not None:
            body["icon"] = icon
        if body:
            _request("PATCH", f"{root}/v1/pages/{pid}", token, body, "write")
        if logo_error is not None:
            _set_write_status(data_dir, ok=False, error=logo_error)
            return False
        return True
    db = _request("GET", f"{root}/v1/databases/{cfg.database_id}", token, None, "query")
    props = {
        n.title: _write_prop(db, n.title, without_gender_marker(title), "title"),
        n.company: _write_prop(db, n.company, company, "rich_text"),
        n.url: _write_prop(db, n.url, url, "url"),
        n.status: {_status_kind(db, n.status): {"name": cfg.sent_status}},
    }
    if n.sent_date:
        props[n.sent_date] = {"date": {"start": day}}
    if n.cover_letter:
        props[n.cover_letter] = {"checkbox": cover_letter}
    icon, logo_error = _try_upload_logo(root, token, data_dir, logo)
    body = {"parent": {"database_id": cfg.database_id}, "properties": props}
    if icon is not None:
        body["icon"] = icon
    _request("POST", f"{root}/v1/pages", token, body, "write")
    if logo_error is not None:
        _set_write_status(data_dir, ok=False, error=logo_error)
        return False
    return True


def _request(
    method: str, url: str, token: str, body: dict[str, Any] | None, action: str = "request"
) -> dict[str, Any]:
    data = json.dumps(body).encode() if body is not None else None
    ctype = "application/json" if body is not None else None
    return _request_raw(method, url, token, data, ctype, action)


def _request_raw(
    method: str,
    url: str,
    token: str,
    data: bytes | None,
    content_type: str | None,
    action: str = "request",
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION}
    if content_type is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        raise NotionError(f"Notion refused the {action}: HTTP {error.code}.") from None
    except (urllib.error.URLError, TimeoutError) as error:
        raise NotionError(f"Notion cannot be reached: {getattr(error, 'reason', error)}.") from None
    except ValueError:
        raise NotionError("Notion answered with something that is not JSON.") from None
    if not isinstance(answer, dict):
        raise NotionError("Notion answered with something that is not a JSON object.")
    return cast(dict[str, Any], answer)


def _pages(config: NotionConfig, token: str, base_url: str) -> list[dict[str, Any]]:
    """Every row of the database, in Notion's order, following next_cursor."""
    url = f"{base_url.rstrip('/')}/v1/databases/{config.database_id}/query"
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        body = {"page_size": 100} | ({"start_cursor": cursor} if cursor else {})
        answer = _request("POST", url, token, body, "query")
        pages += answer.get("results", [])
        cursor = answer.get("next_cursor")
        if not answer.get("has_more") or not cursor:
            return pages


def _rows(
    pages: list[dict[str, Any]], names: Properties
) -> tuple[list[_Row], list[tuple[int, str]]]:
    """The rows applAI can key by URL, and the position and problem of each other one."""
    rows: dict[str, _Row] = {}
    errors: list[tuple[int, str]] = []
    for position, page in enumerate(pages, start=1):
        properties = cast(dict[str, Any], page.get("properties") or {})
        values: dict[str, str | None] = {}
        for role in ("url", "title", "company", "status"):
            name = getattr(names, role)
            if name not in properties:
                errors.append((position, f"no property named as properties.{role}"))
                break
            values[role] = _text(properties[name])
        else:
            url, title, company = values["url"], values["title"], values["company"]
            if not url:
                errors.append((position, "no URL, so no offer to key it by"))
            elif url in rows:
                errors.append((position, f"repeats the URL of row {rows[url].position}"))
            else:
                rows[url] = _Row(position, url, title or "", company or "", values["status"])
    return list(rows.values()), errors


def _text(prop: dict[str, Any]) -> str | None:
    """A property's value as plain text, or None if it is empty or of an unread type."""
    kind = prop.get("type")
    value = prop.get(kind) if isinstance(kind, str) else None
    if isinstance(value, str):  # url, email, phone_number
        text = value
    elif isinstance(value, list):  # title, rich_text
        text = "".join(str(part.get("plain_text", "")) for part in cast(list[Any], value))
    elif isinstance(value, dict):  # status, select
        text = str(cast(dict[str, Any], value).get("name") or "")
    else:
        return None
    return text.strip() or None
