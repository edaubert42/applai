"""Helpers that several test files use: each is defined here once, not copied into each file."""

import subprocess
import traceback
from collections import deque
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx2
import yaml
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Connection, Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, AgentSpec, FakeBackend
from applai.app import create_app
from applai.database import open_database
from applai.models import Offer, Triage
from applai.watch.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"


def git(repo: Path, *args: str) -> str:
    """Run git in repo and return what it printed."""
    done = subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    )
    return done.stdout.strip()


def commit_files(repo: Path, files: dict[str, str]) -> None:
    """Write files into repo and commit them."""
    for name, content in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "work")


def everything_said(error: BaseException) -> str:
    """The message, the traceback, and every exception chained to the error."""
    said = "".join(traceback.format_exception(error))
    chained = error.__cause__ or error.__context__
    return said + (everything_said(chained) if chained else "")


def alembic_config(connection: Connection | None = None) -> Config:
    """The Alembic configuration of the migrations, run on connection when given."""
    config = Config()
    config.set_main_option("script_location", "applai:migrations")
    config.attributes["connection"] = connection
    return config


def stored_offers(data_dir: Path) -> list[Offer]:
    """Every offer of the database in data_dir, by id."""
    engine = open_database(data_dir)
    with Session(engine) as session:
        offers = list(session.scalars(select(Offer).order_by(Offer.id)))
    engine.dispose()
    return offers


def add_offer(engine: Engine, url: str, company: str = "Pivoine Analytics") -> int:
    """A new offer at url, and its id."""
    with Session(engine) as session:
        offer = Offer(user_id=1, url=url, title="Data engineer", company=company)
        session.add(offer)
        session.commit()
        return offer.id


def stored_offer_and_triage(root: Path, offer_id: int) -> tuple[Offer, Triage]:
    """The offer and its triage, read from the database in root."""
    engine = open_database(root)
    with Session(engine, expire_on_commit=False) as s:
        offer = s.get_one(Offer, offer_id)
        triage = s.scalars(select(Triage).where(Triage.offer_id == offer_id)).one()
    engine.dispose()
    return offer, triage


def edit_cv_source(
    data_dir: Path, change: Callable[[dict[str, Any]], object], lang: str = "fr"
) -> None:
    """Rewrite the CV source of lang after change(source)."""
    path = data_dir / "cv" / f"cv_{lang}.yaml"
    source = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(source)
    path.write_text(yaml.safe_dump(source, allow_unicode=True), encoding="utf-8")


def offline_client() -> httpx2.Client:
    """The HTTP client of an app whose test reads no page: every address is unreachable."""

    def unreachable(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("a test reaches no network", request=request)

    return httpx2.Client(transport=httpx2.MockTransport(unreachable))


@contextmanager
def client_with(data_dir: Path, backend: FakeBackend | None = None) -> Generator[TestClient]:
    """The app on data_dir, its model calls answered by backend when there is one."""
    watch = (
        Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
        if backend is not None
        else None
    )
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


class ScriptedBackend:
    """Model calls answered in turn: each item is a result, or the error the call raises."""

    def __init__(self, items: list[AgentResult | Exception]) -> None:
        self._items: deque[AgentResult | Exception] = deque(items)
        self.specs: list[AgentSpec] = []

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        item = self._items.popleft()
        if isinstance(item, Exception):
            raise item
        return item
