"""By hand: an application applAI created and never got further with (created, no form read) is
taken over by hand from « Générer »; it then has the shape of any by-hand application and no
agent writes on it. The real app on a real database; the network and the models are mocked."""

import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from letters import padded
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from starlette.datastructures import State

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.app import create_app
from applai.control import supervisor
from applai.database import open_database
from applai.models import Application, Offer, Scan, Supervision
from applai.pipeline.drafting import draft_in_background
from applai.texts.capture import JOBTEASER_WAITING, find_form
from applai.texts.form_reader import read_in_chrome, to_read
from applai.trace import trace
from applai.watch.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
ADDRESS = "http://127.0.0.1:8000"
URL = "https://jobs.example.org/pivoine-analytics/data-engineer"
JOBTEASER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer"
FORM = "https://careers.pivoine.example/apply/data-engineer"
ATS = "https://jobs.lever.co/pivoine/4f2a-data-engineer"  # its own form, found without a request
NAME: dict[str, Any] = {"label": "Nom complet", "type": "text", "required": True, "options": [],
                        "page": 1}  # fmt: skip
READ = AgentResult(output={"fields": [NAME], "error": None, "reason": None},
                   usage=Usage(model="claude-sonnet-5-5", duration_ms=61000))  # fmt: skip
TIMEOUT = AgentError("form_reader", FailureKind.TIMEOUT)
STOPPED = {"form_url": FORM, "form_url_error": "form_not_allowed",
           "form_agent_error": "form_agent_timeout"}  # fmt: skip


class During(FakeBackend):
    """The models: each run in Chrome calls during first, as if it happened while it ran."""

    def __init__(self, *results: AgentResult | Exception, during: Callable[[], None]):
        super().__init__(results)
        self.during = during

    def run_in_chrome(self, spec: AgentSpec, settings: Path, cwd: Path | None = None) -> Any:
        self.during()
        return super().run_in_chrome(spec, settings, cwd)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    write_profile_without_cv_sources(tmp_path)
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():  # today's scan is done: none at startup
        now = datetime.now(UTC).replace(tzinfo=None)
        session.add(Scan(user_id=1, by_hand=False, started_at=now, finished_at=now, errors=[]))
    yield engine
    engine.dispose()


class Client(TestClient):
    """The real app's client, with its watch and its own engine."""

    watch: Watch
    state: State

    @property
    def engine(self) -> Engine:
        """The app's engine, opened as the client starts the app."""
        engine: Engine = self.state.engine
        return engine


def _client(tmp_path: Path, backend: FakeBackend) -> Client:
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(404)))
    watch = Watch(http=http, runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
    app.state.address = ADDRESS  # as applai serve sets it: the form_reader may run
    client = Client(app, base_url="http://127.0.0.1")
    client.watch, client.state = watch, app.state
    return client


def _stuck(engine: Engine, url: str = URL, **values: Any) -> int:
    """The fictional Pivoine Analytics' accepted offer at url and its application, created and
    by default with no form step run: its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title="Data engineer H/F", company="Pivoine Analytics",
                      description="Pivoine Analytics aide les bibliothèques à prêter mieux.",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, **{"state": "created", **values})
        session.add(application)
        session.flush()
        return application.id


def _take_over(client: TestClient, url: str = URL) -> Any:
    return client.post("/api/by-hand", json={"url": url})


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _row(client: TestClient, application_id: int) -> dict[str, Any]:
    board = client.get("/api/applications").json()
    return next(r for rows in board.values() for r in rows if r["id"] == application_id)


def _letter() -> list[AgentResult]:
    """Drafting's letter citing F1, then the judge's verdicts on its three sentences."""
    texts = ("Je suis data engineer depuis six ans.", "Pivoine Analytics m'intéresse.", "Merci.")
    paragraphs = padded([[{"text": text, "facts": ["F1"]}] for text in texts])
    verdicts = [{"supported": True, "reason": None}] * 3
    return [AgentResult(output={"answers": {}, "formal": False, "cover_letter": paragraphs},
                        usage=Usage(model="claude-opus-5-5", duration_ms=9000)),
            AgentResult(output={"verdicts": verdicts},
                        usage=Usage(model="claude-sonnet-5-5", duration_ms=1000))]  # fmt: skip


def test_a_created_application_with_no_form_read_is_taken_over_listed_and_gets_a_letter(
    tmp_path: Path, engine: Engine
):
    application_id = _stuck(engine)

    with _client(tmp_path, FakeBackend(_letter())) as client:
        taken = _take_over(client)
        row = _row(client, application_id)
        generated = client.post(f"/api/applications/{application_id}/generate",
                                json={"kind": "cover_letter", "language": "fr"})  # fmt: skip

    assert taken.status_code == 201, taken.text
    assert taken.json() == {"application_id": application_id, "title": "Data engineer H/F",
                            "company": "Pivoine Analytics", "language": "fr",
                            "cv_title": "Data engineer"}  # fmt: skip
    assert row["by_hand_at"] == "2026-11-20T12:00:00Z"  # « Générer » lists the rows by hand
    assert generated.status_code == 200, generated.text
    assert [a["kind"] for a in generated.json()["answers"]] == ["cover_letter"]
    application = _get(engine, application_id)
    assert (application.state, application.by_hand_at) == ("created", NOON.replace(tzinfo=None))


def test_a_failed_form_step_taken_over_is_no_longer_blocked_and_no_route_starts_an_agent(
    tmp_path: Path, engine: Engine
):
    application_id = _stuck(engine, **STOPPED)
    backend = FakeBackend([])
    runner = AgentRunner(backend)
    supervisor.tick(engine, tmp_path, runner, lambda: NOON)  # marks the form step blocked

    with _client(tmp_path, backend) as client:
        before = _row(client, application_id)
        taken = _take_over(client)
        after = _row(client, application_id)
        refusals = [
            client.post(f"/api/applications/{application_id}/{route}").status_code
            for route in ("retry-capture", "resume-capture", "draft", "fill", "review")
        ]
        pasted = client.put(f"/api/applications/{application_id}/form-url", json={"url": FORM})
        supervisor.tick(engine, tmp_path, runner, lambda: NOON)

    assert before["blocked"] is not None and before["cause"] is not None
    assert taken.status_code == 201
    assert (after["blocked"], after["cause"]) == (None, None)
    with Session(engine) as session:
        assert supervisor.blocked(session, 1) == {}
        assert len(list(session.scalars(select(Supervision)))) == 1  # the mark before, no other
    assert refusals == [409] * 5 and pasted.status_code == 409
    assert backend.specs == []
    application = _get(engine, application_id)
    assert (application.form_url, application.form_url_error) == (FORM, "form_not_allowed")


def test_no_agent_runs_on_an_application_taken_over(tmp_path: Path, engine: Engine):
    waiting = _stuck(engine, JOBTEASER, form_url_error=JOBTEASER_WAITING)  # for the extension
    unlooked = _stuck(engine, ATS)  # its form's URL not yet looked for
    found = _stuck(engine, form_url=FORM)  # its form not yet read
    backend = FakeBackend([READ])

    with _client(tmp_path, backend) as client:
        assert [_take_over(client, url).status_code for url in (JOBTEASER, ATS, URL)] == [201] * 3
        links = client.get("/api/browser/apply-links", headers=EXTENSION).json()
        html = {"html": f"<a href='{FORM}'>Postuler</a>"}
        page = client.post(f"/api/browser/apply-links/{waiting}", json=html, headers=EXTENSION)
        find_form(engine, unlooked, client.watch.http)
        read_in_chrome(engine, tmp_path, client.watch.runner, found, ADDRESS, lambda: NOON,
                       draft_in_background)  # fmt: skip
        drafted = client.post(f"/api/applications/{found}/draft")

    assert (links, page.status_code, drafted.status_code) == ([], 409, 409)
    applications = [_get(engine, i) for i in (waiting, unlooked, found)]
    assert [(a.form_url, a.form_url_error) for a in applications] == [
        (None, JOBTEASER_WAITING), (None, None), (FORM, None)]  # fmt: skip
    assert not any(to_read(a) for a in applications)
    assert {(a.state, a.form_fields is None, a.form_agent_error) for a in applications} == {
        ("created", True, None)}  # fmt: skip
    assert backend.specs == []


@pytest.mark.parametrize("result", [READ, TIMEOUT], ids=["read", "failed"])
def test_a_form_read_in_flight_when_it_is_taken_over_writes_nothing_on_it_and_its_run_says_why(
    tmp_path: Path, engine: Engine, result: AgentResult | Exception
):
    application_id = _stuck(engine, form_url=FORM)
    taken: list[int] = []
    backend = During(result, during=lambda: taken.append(_take_over(client).status_code))

    with _client(tmp_path, backend) as client:
        read_in_chrome(engine, tmp_path, client.watch.runner, application_id, ADDRESS,
                       lambda: NOON, draft_in_background)  # fmt: skip

    assert taken == [201]
    application = _get(engine, application_id)
    assert (application.state, application.form_fields) == ("created", None)
    assert application.by_hand_at is not None
    assert (application.form_agent_error, application.form_agent_reason) == (None, None)
    [run] = trace(engine, application.offer_id).runs
    assert (run.agent, run.outcome) == ("form_reader", "ok" if result is READ else "timeout")


def test_a_take_over_landing_while_a_read_form_is_stored_waits_and_is_refused(
    tmp_path: Path, engine: Engine
):
    application_id = _stuck(engine, form_url=FORM)
    answers: list[int] = []

    def storing() -> datetime:  # read_in_chrome asks the time as it stores the form
        thread = threading.Thread(target=lambda: answers.append(_take_over(client).status_code))
        thread.start()
        thread.join(1)  # the take-over lands now; held back, it waits until the form is stored
        threads.append(thread)
        return NOON

    threads: list[threading.Thread] = []
    with _client(tmp_path, FakeBackend([READ])) as client:
        read_in_chrome(engine, tmp_path, client.watch.runner, application_id, ADDRESS, storing,
                       draft_in_background)  # fmt: skip
        [thread] = threads
        thread.join(30)

    assert answers == [409]
    application = _get(engine, application_id)
    assert (application.by_hand_at, application.state != "created") == (None, True)  # drafted
    assert application.form_fields == [{k: v for k, v in NAME.items() if k != "page"}]


def test_two_take_overs_at_once_leave_one_by_hand_application_and_the_second_is_taken(
    tmp_path: Path, engine: Engine
):
    application_id = _stuck(engine)
    both_read = threading.Barrier(2, timeout=10)

    with _client(tmp_path, FakeBackend([])) as client, ThreadPoolExecutor(2) as pool:

        def written(_: Any, __: Any, statement: str, *___: Any) -> None:
            if statement.startswith("UPDATE applications SET by_hand_at"):
                both_read.wait()  # neither writes before both have read the application

        event.listen(client.engine, "before_cursor_execute", written)
        calls = [pool.submit(_take_over, client) for _ in range(2)]
        answers = sorted((call.result(30) for call in calls), key=lambda a: a.status_code)

    [added, refused] = answers
    assert (added.status_code, added.json()["application_id"]) == (201, application_id)
    assert refused.status_code == 409
    assert refused.json()["detail"]["taken"]["application_id"] == application_id
    assert _get(engine, application_id).by_hand_at == NOON.replace(tzinfo=None)


@pytest.mark.parametrize(
    "values",
    [{"state": "form_captured", "form_fields": [NAME]}, {"state": "drafted"},
     {"state": "sent"}, {"state": "dropped"}, {"form_fields": [NAME]},
     {"by_hand_at": datetime(2026, 11, 19, 9, 0)}],
    ids=["form_captured", "drafted", "sent", "dropped", "created_with_its_form", "by_hand"],
)  # fmt: skip
def test_an_application_in_another_state_or_already_by_hand_is_taken_and_nothing_changes(
    tmp_path: Path, engine: Engine, values: dict[str, Any]
):
    application_id = _stuck(engine, **values)
    before = _get(engine, application_id)

    with _client(tmp_path, FakeBackend([])) as client:
        refused = _take_over(client)

    assert refused.status_code == 409
    taken = refused.json()["detail"]["taken"]
    assert (taken["application_id"], taken["state"]) == (application_id, before.state)
    after = _get(engine, application_id)
    columns = ("state", "by_hand_at", "form_fields", "updated_at")
    assert [getattr(after, c) for c in columns] == [getattr(before, c) for c in columns]


def test_a_send_outside_records_the_send_of_an_application_taken_over(
    tmp_path: Path, engine: Engine
):
    application_id = _stuck(engine, **STOPPED)

    with _client(tmp_path, FakeBackend([])) as client:
        assert _take_over(client).status_code == 201
        sent = client.post(f"/api/applications/{application_id}/sent-outside")
        board = client.get("/api/applications").json()

    assert sent.status_code == 204
    assert _get(engine, application_id).state == "sent"
    [row] = board["sent"]
    assert (row["id"], row["by_hand_at"], row["sent_outside"]) == (
        application_id, "2026-11-20T12:00:00Z", True)  # fmt: skip
