"""An application whose CV tailoring was dropped at render is tailored again: « Rouvrir les
réponses » runs cv_tailoring again under Drafting's lock, and the candidate's own title line needs
no tailoring (applai.texts.cv_tailoring). In the real app; the models are mocked."""

import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from cv_correcting import REORDER, REWORD, application_url, decide_change, served_cv
from cv_tailoring import (
    FORECAST,
    INTRO,
    cv_application,
    cv_changes,
    drafted,
    flat_text,
    tailored_cv,
)
from cv_tailoring import data_dir as data_dir  # fixture
from demo_cv import demo_headline
from fastapi.testclient import TestClient
from helpers import offline_client
from pivoine_filling import NOON
from sqlalchemy import Engine

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend
from applai.app import create_app
from applai.texts.cv_tailoring import AGENT
from applai.watch.scan import Watch

DASHED = "Prévision des délais \N{EM DASH} 120 entrepôts."  # fails the CV's dash check
BULLET = "Animation d'un atelier mensuel de revue de données avec les équipes métier."
FAILED = AgentError(AGENT, FailureKind.TIMEOUT)


def _client(data_dir: Path, backend: FakeBackend) -> TestClient:
    watch = Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _dropped(engine: Engine, data_dir: Path) -> int:
    """A tailored application whose reword the candidate edited with an em dash, its answers
    checked: the fill renders it, the check fails and the tailoring is dropped."""
    application_id = drafted(engine, data_dir, tailored_cv(REWORD))
    with _client(data_dir, FakeBackend([])) as client:
        [reword] = client.get(application_url(application_id, "/draft")).json()["cv_changes"]
        edited = decide_change(client, application_id, reword["id"], decision="edit", text=DASHED)
        assert edited.status_code == 200
        assert client.post(application_url(application_id, "/answers-checked")).status_code == 204
    assert cv_application(engine, application_id).cv_photo is None
    return application_id


def _reopen(client: TestClient, application_id: int) -> int:
    return client.post(application_url(application_id, "/reopen-answers")).status_code


def _cv_draft(client: TestClient, application_id: int) -> tuple[object, ...]:
    draft = client.get(application_url(application_id, "/draft")).json()
    changes = [(c["op"], c["status"]) for c in draft["cv_changes"]]
    return draft["state"], draft["draft_error"], draft["cv_headline"], changes


def test_a_drafted_application_without_tailoring_takes_a_headline_and_its_fill_attaches_it(
    engine: Engine, data_dir: Path
):
    application_id = drafted(engine, data_dir, backend=FakeBackend([FAILED]))
    assert cv_application(engine, application_id).cv_photo is None

    with _client(data_dir, FakeBackend([])) as client:
        edited = client.post(
            application_url(application_id, "/cv/headline"), json={"text": "Data lead"}
        )
        checked = client.post(application_url(application_id, "/answers-checked")).status_code
        pdf = flat_text(served_cv(client, application_id))

    assert (edited.status_code, edited.json()["cv_headline"], checked) == (200, "Data lead", 204)
    assert "Data lead" in pdf and demo_headline("fr", "permanent") not in pdf


def test_the_review_gives_the_check_that_dropped_the_tailoring(engine: Engine, data_dir: Path):
    application_id = _dropped(engine, data_dir)

    with _client(data_dir, FakeBackend([])) as client:
        review = client.get(application_url(application_id, "/review")).json()

    assert review["cv_warning"] == "cv_untailored: cv_dashes:1"


STALE = {  # what the CV source had when it was tailored, and the changes still applied
    "a bullet": (BULLET, "Animation d'un atelier.", ["intro"], INTRO),
    "the intro": ("data depuis six ans", "data depuis sept ans", ["reword"], FORECAST),
}


@pytest.mark.parametrize("changed", STALE)
def test_a_change_that_no_longer_applies_is_left_out_alone_and_said_until_the_next_tailoring(
    engine: Engine, data_dir: Path, changed: str
):
    was, now, kept, text = STALE[changed]
    cv = tailored_cv(REWORD, intro=INTRO, intro_facts=("F3",))
    application_id = drafted(engine, data_dir, cv)
    source = data_dir / "cv" / "cv_fr.yaml"

    with _client(data_dir, FakeBackend([])) as client:
        for change in client.get(application_url(application_id, "/draft")).json()["cv_changes"]:
            decide_change(client, application_id, change["id"], decision="accept")
        assert was in source.read_text()
        source.write_text(source.read_text().replace(was, now))
        checked = client.post(application_url(application_id, "/answers-checked")).status_code
        first = client.get(application_url(application_id, "/review")).json()["cv_warning"]
        planned_again = client.post(application_url(application_id, "/fill")).status_code
        pdf = flat_text(served_cv(client, application_id))
        review = client.get(application_url(application_id, "/review")).json()

    assert (checked, planned_again) == (204, 202)
    assert (first, review["cv_warning"]) == ("cv_change_left_out", "cv_change_left_out")
    assert "Analytics engineer" in pdf and now in pdf and was not in pdf
    assert text in pdf and (INTRO in pdf) == (kept == ["intro"])
    assert [change.op for change in cv_changes(engine)] == kept


def test_a_cv_source_that_cannot_be_read_fails_the_fill_keeps_every_change_and_a_retry_renders(
    engine: Engine, data_dir: Path
):
    application_id = drafted(engine, data_dir, tailored_cv(REWORD))
    source = data_dir / "cv" / "cv_fr.yaml"
    valid = source.read_text()

    with _client(data_dir, FakeBackend([])) as client:
        [change] = client.get(application_url(application_id, "/draft")).json()["cv_changes"]
        decide_change(client, application_id, change["id"], decision="accept")
        source.write_text("name: [")  # read in the middle of a save
        client.post(application_url(application_id, "/answers-checked"))
        failed = client.get(application_url(application_id, "/review")).json()
        kept = [change.status for change in cv_changes(engine)]
        source.write_text(valid)
        again = client.post(application_url(application_id, "/fill")).status_code
        retried = client.get(application_url(application_id, "/review")).json()
        pdf = flat_text(served_cv(client, application_id))

    assert failed["fill_error"] and failed["state"] == "answers_checked"
    assert kept == ["accepted"]
    assert (again, retried["fill_error"], retried["cv_warning"]) == (202, None, None)
    assert FORECAST in pdf and "Analytics engineer" in pdf


@pytest.mark.parametrize(
    ("photo", "intro", "other"),
    [
        ("unknown", None, "cv_no_photo"),
        ("without", " ".join(["données"] * 900) + ".", "cv_intro_over_one_page"),
    ],
)
def test_a_change_left_out_hides_no_other_warning_and_correct_says_it_too(
    engine: Engine, data_dir: Path, photo: str, intro: str | None, other: str
):
    facts = {"intro": INTRO, "intro_facts": ("F3",)} if intro else {}
    cv = tailored_cv(REWORD, photo=photo, **facts)  # type: ignore[arg-type]
    application_id = drafted(engine, data_dir, cv)
    source = data_dir / "cv" / "cv_fr.yaml"

    with _client(data_dir, FakeBackend([])) as client:
        for change in client.get(application_url(application_id, "/draft")).json()["cv_changes"]:
            how = {"decision": "accept"}
            if change["op"] == "intro":
                how = {"decision": "edit", "text": str(intro)}
            decide_change(client, application_id, change["id"], **how)
        source.write_text(source.read_text().replace(BULLET, "Animation d'un atelier."))
        client.post(application_url(application_id, "/answers-checked"))
        warning = client.get(application_url(application_id, "/review")).json()["cv_warning"]
        assert _reopen(client, application_id) == 204
        correct = client.get(application_url(application_id, "/draft")).json()["cv_warning"]

    assert warning == correct == f"cv_change_left_out: {other}"


def test_a_source_cv_that_fails_its_checks_is_a_coded_fill_error_and_a_retry_clears_it(
    engine: Engine, data_dir: Path
):
    application_id = drafted(engine, data_dir, backend=FakeBackend([FAILED]))
    source = data_dir / "cv" / "cv_fr.yaml"
    valid = source.read_text()
    source.write_text(valid.replace(BULLET, DASHED))

    with _client(data_dir, FakeBackend([])) as client:
        client.post(application_url(application_id, "/answers-checked"))
        failed = client.get(application_url(application_id, "/review")).json()
        source.write_text(valid)
        again = client.post(application_url(application_id, "/fill")).status_code
        retried = client.get(application_url(application_id, "/review")).json()

    assert failed["fill_error"] == "cv_checks_failed:cv_fr.yaml: cv_dashes:1"
    assert failed["state"] == "answers_checked"
    assert (again, retried["fill_error"]) == (202, None)


def test_reopening_an_application_whose_tailoring_was_dropped_tailors_its_cv_again(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    backend = FakeBackend([tailored_cv(REORDER)])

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
    backend = FakeBackend([tailored_cv(REORDER), tailored_cv(REORDER)], hold)

    with _client(data_dir, backend) as client, ThreadPoolExecutor(2) as pool:
        first = pool.submit(_reopen, client, application_id)
        try:
            assert backend.started.wait(10)
            checked = client.post(application_url(application_id, "/answers-checked")).status_code
            second = pool.submit(_reopen, client, application_id)  # a run it started would wait
            refused = second.result(5) if checked == 409 else None
        finally:
            hold.set()
        answers = (first.result(30), checked, refused)

    application = cv_application(engine, application_id)
    assert answers == (204, 409, 409)
    assert [spec.name for spec in backend.specs] == [AGENT]
    # the gate stayed open while it ran: the tailoring was kept
    assert (application.state, application.cv_photo is not None) == ("drafted", True)


def test_a_failed_tailoring_says_so_keeps_the_application_drafted_and_a_retry_is_safe(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    backend = FakeBackend([FAILED, tailored_cv(REORDER)])

    with _client(data_dir, backend) as client:
        reopened = _reopen(client, application_id)
        failed = _cv_draft(client, application_id)
        checked = client.post(application_url(application_id, "/answers-checked")).status_code
        again = _reopen(client, application_id)
        retried = _cv_draft(client, application_id)

    assert (reopened, checked, again) == (204, 204, 204)
    assert failed == ("drafted", str(FAILED), None, [])
    assert retried == ("drafted", None, "Analytics engineer", [("reorder", "pending")])
    assert len(backend.specs) == 2


def _tailoring(client: TestClient, application_id: int) -> tuple[bool, str | None]:
    draft = client.get(application_url(application_id, "/draft")).json()
    return draft["cv_tailoring"], draft["draft_error"]


@pytest.mark.parametrize(
    ("result", "failure"), [(tailored_cv(REORDER), None), (FAILED, str(FAILED))]
)
def test_the_draft_says_the_cv_is_being_tailored_until_the_run_ends(
    engine: Engine, data_dir: Path, result: AgentResult | AgentError, failure: str | None
):
    application_id = _dropped(engine, data_dir)
    hold = threading.Event()
    backend = FakeBackend([result], hold)

    with _client(data_dir, backend) as client, ThreadPoolExecutor(1) as pool:
        before = _tailoring(client, application_id)
        first = pool.submit(_reopen, client, application_id)
        try:
            assert backend.started.wait(10)
            during = _tailoring(client, application_id)
        finally:
            hold.set()
        first.result(30)
        after = _tailoring(client, application_id)

    assert (before, during, after) == ((False, None), (True, None), (False, failure))


def test_applai_restarted_during_the_tailoring_no_longer_says_it_runs(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    hold = threading.Event()
    backend = FakeBackend([tailored_cv(REORDER)], hold)

    with _client(data_dir, backend) as client, ThreadPoolExecutor(1) as pool:
        first = pool.submit(_reopen, client, application_id)
        try:
            assert backend.started.wait(10)
            with _client(data_dir, FakeBackend([])) as restarted:
                after = _tailoring(restarted, application_id)
        finally:
            hold.set()
        first.result(30)

    assert after == (False, None)


def test_a_headline_set_while_the_cv_is_tailored_is_kept_with_the_agents_changes(
    engine: Engine, data_dir: Path
):
    application_id = _dropped(engine, data_dir)
    hold = threading.Event()
    backend = FakeBackend([tailored_cv(REORDER)], hold)

    with _client(data_dir, backend) as client, ThreadPoolExecutor(1) as pool:
        first = pool.submit(_reopen, client, application_id)
        try:
            assert backend.started.wait(10)
            edited = client.post(
                application_url(application_id, "/cv/headline"), json={"text": "Data lead"}
            )
        finally:
            hold.set()
        reopened = first.result(30)
        draft = _cv_draft(client, application_id)

    assert (reopened, edited.status_code) == (204, 200)
    assert draft == ("drafted", None, "Data lead", [("reorder", "pending")])
