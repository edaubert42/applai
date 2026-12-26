"""What the tests of the LinkedIn search and its readers share: LinkedIn's public pages, and the
fictional MCP server."""

import json
import re
import shlex
import sys
from collections.abc import Callable, Iterator, Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from scan_setup import CARD, Clock, seed_rows
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.models import Scan
from applai.offers.triage import TRIAGE_MODEL
from applai.watch.scan import Watch

SERVER = Path(__file__).parent / "fixtures" / "linkedin_mcp_server.py"
TRIAGED = AgentResult(
    output=CARD, usage=Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300)
)
AI, DATA = ["AI Engineer", "AI Developer"], ["Data engineer"]
AI_QUERY, DATA_QUERY = '"AI Engineer" OR "AI Developer"', '"Data engineer"'
EMPTY = '<html><body><section class="no-results"><h1>Aucun résultat</h1></section></body></html>'
SIGN_IN = "<html><body><form><h1>Sign in</h1></form></body></html>"
AUTHWALL = httpx2.Response(302, headers={"Location": "https://www.linkedin.com/authwall"})

type Answer = httpx2.Response | Exception


def offer_page(note: str = "", text: str = "Python et SQL.") -> httpx2.Response:
    """An offer's public page as LinkedIn lays it out: the text marked, around it the banner and
    other offers, and the sign-in form."""
    return httpx2.Response(
        200,
        text=f"""<html><head><meta property="og:image" content="/share.png"></head><body><main>
        <section class="top-card-layout"><h1>AI Engineer</h1><p>{note}</p></section>
        <div class="show-more-less-html"><div class="show-more-less-html__markup relative">
        <p>Pivoine Analytics<br>recrute.</p><div><ul><li>{text}</li><li>RAG</li></ul></div></div>
        <button>Show more</button></div><section><h2>Similar jobs</h2>
        <div class="show-more-less-html__markup">Florist</div></section></main>
        <form><input type="password"></form></body></html>""",
    )


def card(job: int | str, title: str = "AI Engineer", company: str = "Pivoine Analytics") -> str:
    """One offer as LinkedIn's public page lays it out."""
    return (
        f'<li><div class="base-card base-search-card" data-entity-urn="urn:li:jobPosting:{job}">'
        f'<a href="https://fr.linkedin.com/jobs/view/x-{job}?trk=x"><span class="sr-only">Offre'
        f'</span></a><h3 class="base-search-card__title">\n {title}\n </h3>'
        f'<h4 class="base-search-card__subtitle"><a href="#">\n {company}\n </a></h4>'
        '<span class="job-search-card__location">\n Paris\n </span><time>2 h</time></div></li>'
    )


def results(*cards: str) -> httpx2.Response:
    return httpx2.Response(200, text=f"<html><body><ul>{''.join(cards)}</ul></body></html>")


def write_searches(
    directory: Path, *searches: list[str], place: str | None = "Paris", words: Sequence[str] = ()
) -> None:
    profile = yaml.safe_load(profile_without_cv_sources())
    profile["targets"]["linkedin_searches"] = list(searches)
    if place is not None:
        profile["targets"]["linkedin_place"] = place
    profile["triage"]["linkedin_title_words"] = list(words)
    (directory / "profile.yaml").write_text(yaml.safe_dump(profile, allow_unicode=True))


class LinkedIn:
    """LinkedIn's public pages: a search's next answer, else an empty list; an offer's answer, else
    its page; a cookie with each. Triage answers triages."""

    def __init__(self, clock: Clock, triages: Sequence[AgentResult | Exception] = ()) -> None:
        self.answers: list[Answer] = []
        self.requests: list[httpx2.Request] = []  # the searches
        self.offers: dict[int, Answer] = {}
        self.views: list[tuple[int, datetime]] = []  # each offer page asked, and when
        self.others: list[httpx2.Request] = []  # the offer pages and any other URL
        self.on_view: Callable[[int], object] = lambda job: None  # before its page is answered
        self.clock, self.backend = clock, FakeBackend(triages or [TRIAGED] * 100)
        agent, network = {"User-Agent": "applAI/test"}, httpx2.MockTransport(self)
        client = httpx2.Client(transport=network, headers=agent, follow_redirects=True)
        runner = AgentRunner(self.backend)
        self.watch = Watch(http=client, runner=runner, ms_client_id=None, sleep=clock.sleep)

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/jobs/search":
            self.requests.append(request)
            answer = self.answers.pop(0) if self.answers else httpx2.Response(200, text=EMPTY)
        else:
            self.others.append(request)
            answer = self._offer(request.url.path)
        if isinstance(answer, Exception):
            raise answer
        answer.headers["Set-Cookie"] = "bcookie=x; Domain=.linkedin.com; Path=/"
        return answer

    def asked(self) -> list[tuple[str, str]]:
        """Each request's keywords and period."""
        return [(r.url.params["keywords"], r.url.params["f_TPR"]) for r in self.requests]

    def _offer(self, path: str) -> Answer:
        found = re.fullmatch(r"/jobs/view/(?:\S+-)?(\d+)", path)
        if found is None:
            return httpx2.Response(200, content=b"png", headers={"Content-Type": "image/png"})
        job = int(found[1])
        self.views.append((job, self.clock()))
        self.on_view(job)
        return self.offers.get(job, offer_page())


class FictionalServer:
    """The fictional LinkedIn MCP server's jobs, the tool calls it received, and its starts."""

    def __init__(self, directory: Path) -> None:
        self.jobs_file = directory / "jobs.json"
        self.calls_file = directory / "calls.jsonl"
        self.starts_file = directory / "starts.txt"
        self.jobs_file.write_text("{}")
        files = (self.jobs_file, self.calls_file, self.starts_file)
        self.command = shlex.join([sys.executable, str(SERVER), *map(str, files)])

    def serve(self, jobs: dict[str, Any]) -> None:
        self.jobs_file.write_text(json.dumps(jobs))

    def calls(self) -> list[dict[str, Any]]:
        if not self.calls_file.exists():
            return []
        return [json.loads(line) for line in self.calls_file.read_text().splitlines()]

    def starts(self) -> list[int]:
        """The process id of each server started, in order."""
        if not self.starts_file.exists():
            return []
        return [int(line) for line in self.starts_file.read_text().splitlines()]


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_searches(tmp_path, AI)
    done = datetime(2026, 11, 20, 9, 31)  # the last slot's, in UTC: none starts with the app
    seed_rows(tmp_path, Scan(user_id=1, by_hand=False, started_at=done, finished_at=done))
    return tmp_path


@pytest.fixture
def client(data_dir: Path, linkedin: LinkedIn, clock: Clock) -> Iterator[TestClient]:
    none = data_dir / "none"
    app = create_app(data_dir, frontend_dir=none, watch=linkedin.watch, clock=clock)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def scan_errors(engine: Engine) -> list[str]:
    """The last scan's errors, less Outlook's, which no test sets up."""
    with Session(engine) as session:
        scan = session.scalars(select(Scan).order_by(Scan.id.desc())).first()
        assert scan is not None
        return [error for error in scan.errors if not error.startswith("Outlook")]
