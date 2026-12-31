"""Offers handled by the old workflow, read from its Notion database (ADR 0006).

sync_notion() reads every row of the database notion.yaml names and keeps one offer per row,
keyed by its URL, with origin old_workflow and the row's Notion status copied as text. Read
only. It creates no application and changes no state: it never calls move(), so the gates stay
the candidate's (ADR 0003). An offer applAI found itself keeps its origin; only its title and
company follow Notion, its logo its company. record_sent() writes a sent application to Notion,
updating the matching offer row (by URL, or by company and role) or creating one;
write_progress_in_background() then keeps its status at where the application stands: refused, else
interview, else exchange, else sent. A refusal and its undo write over any status. An interview, an
exchange and their undo write only over sent_status, interview_status or exchange_status: a row the
candidate moved elsewhere is left alone. A send's write keeps the last two, as refused_status,
except that an interview moves a row on from exchange_status.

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
    interview_status: Entretien  # optional, no default: without it an interview writes nothing
    exchange_status: Échange avec la société  # optional, no default: the same for an exchange
    keep_statuses: [Refusée, Entretien]  # optional: statuses never overwritten by sent_status
    archived_statuses: [Abandonnée]  # optional: the scan reads no offer with one of these

Errors name the file, the variable, the row's position or Notion's HTTP status, never a
value: rows and properties are the candidate's data (ADR 0001), and the token is a secret.
"""

import os
import threading
from dataclasses import dataclass
from datetime import UTC, date, datetime
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session, defer

from applai.database import hold_write_lock
from applai.models import LOCAL_USER_ID, Application, Offer, OfferOrigin
from applai.notion import client
from applai.notion.client import NotionError
from applai.orchestrator import SENT_STATES, ApplicationState
from applai.profile import DATA_DIR_VARIABLE
from applai.text import without_gender_marker
from applai.watch.mail import same_offer as same_company_and_title
from applai.watch.match.offer import same_company_and_role, same_offer
from applai.watch.page.logos import IMAGE_TYPES, LOGOS_DIR, cached_logo

TOKEN_VARIABLE = "APPLAI_NOTION_TOKEN"
CONFIG_FILE = "notion.yaml"
SENT_STATUS = "Candidature envoyée"
REFUSED_STATUS = "Refus"
_FOUND_BY_APPLAI = "an offer applAI found itself; only its title and company follow Notion"
_LOGO_TYPES = {suffix: kind for kind, suffix in reversed(IMAGE_TYPES.items())} | {
    ".ico": "image/vnd.microsoft.icon"  # Notion refuses image/x-icon
}
_SYNC_FAILED = "Notion n'a pas pu être lu. Nouvel essai au prochain scan."
LOGOS_NOT_WRITTEN = "notion_logos_not_written"  # recorded on the scan (applai.pipeline.row_logos)
_AMBIGUOUS_MATCH = "several Notion rows match this offer"
Fact = Literal["interview", "exchange"]  # dated on a sent application, its state unmoved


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
    interview_status: Annotated[str, Field(min_length=1)] | None = None
    exchange_status: Annotated[str, Field(min_length=1)] | None = None
    keep_statuses: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    archived_statuses: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @property
    def fact_statuses(self) -> tuple[str, ...]:
        """The statuses of an interview and an exchange, those configured."""
        return tuple(s for s in (self.interview_status, self.exchange_status) if s)

    def status_of(self, standing: tuple[str, ...]) -> str:
        """The status of the first key of standing() that has one; sent_status always does."""
        return next(status for key in standing if (status := getattr(self, key)))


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
# Held by each write of an application, its send's included, from reading it to Notion's answer.
row_lock = threading.Lock()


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
    session: Session, data_dir: Path | str | None = None, *, base_url: str | None = None
) -> SyncReport:
    """Bring the local candidate's offers in line with Notion, in session, without committing.

    data_dir defaults to the directory APPLAI_DATA_DIR names. Every page is read before
    anything is written, so a failed request writes nothing.
    """
    token = os.environ.get(TOKEN_VARIABLE) or _missing_token()
    config = load_config(data_dir)
    rows, errors = _rows(client.query(config.database_id, token, base_url), config.properties)
    logos = Path(os.environ[DATA_DIR_VARIABLE] if data_dir is None else data_dir) / LOGOS_DIR

    hold_write_lock(session)  # an offer another run adds meanwhile is matched, not created twice
    offers = list(
        session.scalars(
            select(Offer).options(defer(Offer.description)).where(Offer.user_id == LOCAL_USER_ID)
        )
    )
    by_url: dict[str, list[Offer]] = {}
    by_title: dict[str, list[Offer]] = {}
    for offer in offers:
        by_url.setdefault(offer.url, []).append(offer)
        if title_key := same_company_and_title(offer.company, offer.title):
            by_title.setdefault(title_key, []).append(offer)
    created = updated = unchanged = 0
    for row in rows:
        matches = _matches(row, offers, by_url, by_title)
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
        offer.logo = cached_logo(row.company, logos) if "company" in changed else offer.logo
        updated, unchanged = (updated + 1, unchanged) if changed else (updated, unchanged + 1)
    session.flush()
    report = tuple(f"row {position}: {problem}" for position, problem in sorted(errors))
    return SyncReport(created, updated, unchanged, report)


def _matches(
    row: _Row,
    offers: list[Offer],
    by_url: dict[str, list[Offer]],
    by_title: dict[str, list[Offer]],
) -> list[Offer]:
    """The offers a row stands for: its exact URL, else the same offer by URL, else the same
    company and title. Only offers already there: two rows never merge into one new offer."""
    if exact := by_url.get(row.url):
        return exact
    if by_same_url := [o for o in offers if same_offer(o.url, row.url)]:
        return by_same_url
    key = same_company_and_title(row.company, row.title)
    return list(by_title.get(key, ())) if key is not None else []


@lru_cache(maxsize=8)
def _parse_config(path: Path, raw: bytes) -> NotionConfig:
    try:
        content = yaml.safe_load(raw)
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


def load_config(data_dir: Path | str | None = None) -> NotionConfig:
    """Read notion.yaml in data_dir, by default the directory APPLAI_DATA_DIR names."""
    if data_dir is None:
        data_dir = os.environ.get(DATA_DIR_VARIABLE) or _missing_data_dir()
    path = Path(data_dir) / CONFIG_FILE
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise NotionError(f"{path}: cannot be read ({error.strerror})") from None
    return _parse_config(path, raw)


def applied_statuses(data_dir: Path | str) -> tuple[str, ...]:
    """The Notion statuses that say the candidate applied: sent, refused, interview, exchange and
    keep statuses.

    Without a readable notion.yaml, the default sent_status: the sync reports the file's error
    where the candidate sees it, and the list that asks must still show."""
    try:
        cfg = load_config(data_dir)
    except NotionError:
        return (SENT_STATUS, REFUSED_STATUS)
    return (cfg.sent_status, cfg.refused_status, *cfg.fact_statuses, *cfg.keep_statuses)


def _missing_token() -> str:
    raise NotionError(f"{TOKEN_VARIABLE} is not set: set it to the Notion integration's token.")


def _missing_data_dir() -> str:
    raise NotionError(
        f"{DATA_DIR_VARIABLE} is not set: set it to the candidate's data directory,"
        " or pass that directory to sync_notion()."
    )


def set_write_status(data_dir: Path, *, ok: bool, error: str | None = None) -> None:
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
            sync_notion(session, data_dir)
            session.commit()
    except Exception:  # NotionError or a database error: either way nothing was committed
        ok = False
    else:
        ok = True
    # A read never hides or replaces the error of a failed write: only its own error is its to set
    if last_write_status(data_dir).last_error not in (None, _SYNC_FAILED):
        return
    set_write_status(data_dir, ok=ok, error=None if ok else _SYNC_FAILED)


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
    write_sent(data_dir, title, company, url, sent_on=sent_on, logo=logo, base_url=base_url)


def write_failed(data_dir: Path, err: Exception) -> None:
    msg = str(err) if isinstance(err, NotionError) else f"Notion write failed: {type(err).__name__}"
    set_write_status(data_dir, ok=False, error=msg)


def standing(app: Application) -> tuple[str, ...]:
    """The keys of notion.yaml that say where a sent application stands, the furthest first."""
    if app.state == ApplicationState.REFUSED:
        return ("refused_status",)
    dated = (("interview_status", app.interview_at), ("exchange_status", app.exchange_at))
    return (*(key for key, at in dated if at is not None), "sent_status")


def write_progress_in_background(
    database: Engine,
    data_dir: Path,
    application_id: int,
    fact: Fact | None = None,
    *,
    base_url: str | None = None,
) -> None:
    """Give the application's Notion row the status of where it stands now (standing). fact is
    what was just recorded or undone, None for a refusal: without its key, or over a status that
    is none of applAI's own for a sent application, nothing is written. No matching row: nothing is
    written, no row is created. One write at a time, each reading the application as it starts, so
    two changes that overlap leave the status of the later one. No row, or one left alone, clears
    no earlier error. Never raises or rolls back."""
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token or not (Path(data_dir) / CONFIG_FILE).is_file():
        return
    with row_lock:
        try:
            with Session(database) as session:
                app = session.get(Application, application_id)
                offer = session.get(Offer, app.offer_id) if app else None
                if app is None or offer is None or app.state not in SENT_STATES:
                    return
                title, company, url, stands = offer.title, offer.company, offer.url, standing(app)
            cfg = load_config(data_dir)
            if fact is not None and getattr(cfg, f"{fact}_status") is None:
                return
            name = cfg.properties.status
            page = _find_existing(base_url, cfg, token, url, company, title)
            if page is None:
                return
            if fact and client.text(page, name) not in (cfg.sent_status, *cfg.fact_statuses):
                return
            status = client.status_value(page, name, cfg.status_of(stands))
            client.update_page(page, {"properties": {name: status}}, token, base_url)
        except Exception as err:
            write_failed(data_dir, err)
        else:
            set_write_status(data_dir, ok=True)


def _find_existing(
    base_url: str | None, cfg: NotionConfig, token: str, url: str, company: str, title: str
) -> dict[str, Any] | None:
    pages = client.query(cfg.database_id, token, base_url)
    matches = rows_of(pages, cfg.properties, url, company, title)
    if len(matches) > 1:
        raise NotionError(_AMBIGUOUS_MATCH)
    return matches[0] if matches else None


def rows_of(
    pages: list[dict[str, Any]], n: Properties, url: str, company: str, title: str
) -> list[dict[str, Any]]:
    """The offer's rows among pages: by URL, else by company and role."""
    return [
        p for p in pages if (row_url := client.text(p, n.url)) and same_offer(row_url, url)
    ] or [
        p
        for p in pages
        if same_company_and_role(client.text(p, n.company), client.text(p, n.title), company, title)
    ]


def logo_file(data_dir: Path, logo: str | None) -> tuple[Path, str] | None:
    """The file of a logo in logos/, and the type Notion takes it as."""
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


def _try_upload_logo(
    base_url: str | None, token: str, data_dir: Path, logo: str | None
) -> tuple[dict[str, Any] | None, str | None]:
    file_info = logo_file(data_dir, logo)
    if file_info is None:
        return None, None
    try:
        return client.upload_file(*file_info, token, base_url), None
    except NotionError as err:
        return None, str(err)


def write_sent(
    data_dir: Path,
    title: str,
    company: str,
    url: str,
    *,
    sent_on: date | None = None,
    logo: str | None = None,
    base_url: str | None = None,
    cover_letter: bool = False,
    stands: tuple[str, ...] = ("sent_status",),
) -> bool:
    token = os.environ.get(TOKEN_VARIABLE, "").strip()
    if not token or not (Path(data_dir) / CONFIG_FILE).is_file():
        return False
    cfg = load_config(data_dir)
    n = cfg.properties
    day = (sent_on or datetime.now().astimezone().date()).isoformat()
    page = _find_existing(base_url, cfg, token, url, company, title)
    if page is not None:
        props: dict[str, Any] = {}
        current_status = client.text(page, n.status)
        status = cfg.status_of(stands)
        kept = (cfg.refused_status, *cfg.fact_statuses)
        behind = current_status == cfg.exchange_status and status == cfg.interview_status
        if current_status not in cfg.keep_statuses and (behind or current_status not in kept):
            props[n.status] = client.status_value(page, n.status, status)
        if n.sent_date and not client.has_date(page, n.sent_date):
            props[n.sent_date] = {"date": {"start": day}}
        icon, logo_error = (
            _try_upload_logo(base_url, token, data_dir, logo)
            if not page.get("icon")
            else (None, None)
        )
        body: dict[str, Any] = {}
        if props:
            body["properties"] = props
        if icon is not None:
            body["icon"] = icon
        if body:
            client.update_page(page, body, token, base_url)
        if logo_error is not None:
            set_write_status(data_dir, ok=False, error=logo_error)
            return False
        return True
    db = client.database(cfg.database_id, token, base_url)
    props = {
        n.title: client.property_value(db, n.title, without_gender_marker(title), "title"),
        n.company: client.property_value(db, n.company, company, "rich_text"),
        n.url: client.property_value(db, n.url, url, "url"),
        n.status: client.status_value(db, n.status, cfg.status_of(stands)),
    }
    if n.sent_date:
        props[n.sent_date] = {"date": {"start": day}}
    if n.cover_letter:
        props[n.cover_letter] = {"checkbox": cover_letter}
    icon, logo_error = _try_upload_logo(base_url, token, data_dir, logo)
    body = {"parent": {"database_id": cfg.database_id}, "properties": props}
    if icon is not None:
        body["icon"] = icon
    client.create_page(body, token, base_url)
    if logo_error is not None:
        set_write_status(data_dir, ok=False, error=logo_error)
        return False
    return True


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
            values[role] = client.text(page, name)
        else:
            url, title, company = values["url"], values["title"], values["company"]
            if not url:
                errors.append((position, "no URL, so no offer to key it by"))
            elif url in rows:
                errors.append((position, f"repeats the URL of row {rows[url].position}"))
            else:
                rows[url] = _Row(position, url, title or "", company or "", values["status"])
    return list(rows.values()), errors
