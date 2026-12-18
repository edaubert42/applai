"""An application whose CV tailoring was dropped at render is tailored again: « Rouvrir les
réponses » runs cv_tailoring again under Drafting's lock, and the candidate's own title line needs
no tailoring (applai.texts.cv_tailoring). In the real app; the models are mocked."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx2
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_cv_correct import (  # type: ignore[import-not-found]
    REORDER,
    REWORD,
    _cv,  # pyright: ignore[reportPrivateUsage]
    _decide,  # pyright: ignore[reportPrivateUsage]
    _url,  # pyright: ignore[reportPrivateUsage]
)
from test_cv_tailoring import (  # type: ignore[import-not-found]
    _application,  # pyright: ignore[reportPrivateUsage]
    _drafted,  # pyright: ignore[reportPrivateUsage]
    _tailored,  # pyright: ignore[reportPrivateUsage]
    _text,  # pyright: ignore[reportPrivateUsage]
)
from test_cv_tailoring import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_filling import NOON  # type: ignore[import-not-found]
from test_filling_cv import _headline  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.agents import AgentError, AgentRunner, FailureKind, FakeBackend
from applai.app import create_app
from applai.texts.cv_tailoring import AGENT
from applai.watch.scan import Watch

DASHED = "Prévision des délais \N{EM DASH} 120 entrepôts."  # fails the CV's dash check
FAILED = AgentError(AGENT, FailureKind.TIMEOUT)


def _client(data_dir: Path, backend: FakeBackend) -> TestClient:
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _dropped(engine: Engine, data_dir: Path) -> int:
    """A tailored application whose reword the candidate edited with an em dash, its answers
    checked: the fill renders it, the check fails and the tailoring is dropped."""
    application_id = _drafted(engine, data_dir, _tailored(REWORD))
    with _client(data_dir, FakeBackend([])) as client:
        [reword] = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        edited = _decide(client, application_id, reword["id"], decision="edit", text=DASHED)
        assert edited.status_code == 200
        assert client.post(_url(application_id, "/answers-checked")).status_code == 204
    assert _application(engine, application_id).cv_photo is None
    return application_id


def _reopen(client: TestClient, application_id: int) -> int:
    return client.post(_url(application_id, "/reopen-answers")).status_code


def _cv_draft(client: TestClient, application_id: int) -> tuple[object, ...]:
    draft = client.get(_url(application_id, "/draft")).json()
    changes = [(c["op"], c["status"]) for c in draft["cv_changes"]]
    return draft["state"], draft["draft_error"], draft["cv_headline"], changes


def test_a_drafted_application_without_tailoring_takes_a_headline_and_its_fill_attaches_it(
    engine: Engine, data_dir: Path
):
    application_id = _drafted(engine, data_dir, backend=FakeBackend([FAILED]))
    assert _application(engine, application_id).cv_photo is None

    with _client(data_dir, FakeBackend([])) as client:
        edited = client.post(_url(application_id, "/cv/headline"), json={"text": "Data lead"})
        checked = client.post(_url(application_id, "/answers-checked")).status_code
        pdf = _text(_cv(client, application_id))

    assert (edited.status_code, edited.json()["cv_headline"], checked) == (200, "Data lead", 204)
    assert "Data lead" in pdf and _headline("fr", "permanent") not in pdf


def test_the_review_gives_the_check_that_dropped_the_tailoring(engine: Engine, data_dir: Path):
    application_id = _dropped(engine, data_dir)

    with _client(data_dir, FakeBackend([])) as client:
        review = client.get(_url(application_id, "/review")).json()

    assert review["cv_warning"] == "cv_untailored: 1 em or en dash found (U+2014, U+2013)"


def test_reopening_an_application_whose_tailoring_was_dropped_tailors_its_cv_again(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    backend = FakeBackend([_tailored(REORDER)])

    with _client(data_dir, backend) as client:
        reopened = _reopen(client, application_id)
        draft = _cv_draft(client, application_id)

    assert reopened == 204
    assert [spec.name for spec in backend.specs] == [AGENT]
    assert draft == ("drafted", None, "Analytics engineer", [("reorder", "pending")])


def test_a_second_reopen_while_the_cv_is_tailored_is_refused_and_it_runs_once(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    hold = threading.Event()
    backend = FakeBackend([_tailored(REORDER), _tailored(REORDER)], hold)

    with _client(data_dir, backend) as client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_reopen, client, application_id)
        try:
            assert backend.started.wait(10)
            checked = client.post(_url(application_id, "/answers-checked")).status_code
            second = pool.submit(_reopen, client, application_id)  # a run it started would wait
            refused = second.result(5) if checked == 409 else None
        finally:
            hold.set()
        answers = (first.result(30), checked, refused)

    application = _application(engine, application_id)
    assert answers == (204, 409, 409)
    assert [spec.name for spec in backend.specs] == [AGENT]
    # the gate stayed open while it ran: the tailoring was kept
    assert (application.state, application.cv_photo is not None) == ("drafted", True)


def test_a_failed_tailoring_says_so_keeps_the_application_drafted_and_a_retry_is_safe(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    backend = FakeBackend([FAILED, _tailored(REORDER)])

    with _client(data_dir, backend) as client:
        reopened = _reopen(client, application_id)
        failed = _cv_draft(client, application_id)
        checked = client.post(_url(application_id, "/answers-checked")).status_code
        again = _reopen(client, application_id)
        retried = _cv_draft(client, application_id)

    assert (reopened, checked, again) == (204, 204, 204)
    assert failed == ("drafted", str(FAILED), None, [])
    assert retried == ("drafted", None, "Analytics engineer", [("reorder", "pending")])
    assert len(backend.specs) == 2


def test_a_headline_set_while_the_cv_is_tailored_is_kept_with_the_agents_changes(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    hold = threading.Event()
    backend = FakeBackend([_tailored(REORDER)], hold)

    with _client(data_dir, backend) as client, ThreadPoolExecutor(1) as pool:
        first = pool.submit(_reopen, client, application_id)
        try:
            assert backend.started.wait(10)
            edited = client.post(_url(application_id, "/cv/headline"), json={"text": "Data lead"})
        finally:
            hold.set()
        reopened = first.result(30)
        draft = _cv_draft(client, application_id)

    assert (reopened, edited.status_code) == (204, 200)
    assert draft == ("drafted", None, "Data lead", [("reorder", "pending")])
