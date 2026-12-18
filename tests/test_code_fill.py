"""Code fill, round one (ADR 0019): the form the extension reads in a copilot tab is captured, and
the fields code knows without a model are planned. In the real app on a real database; the
models are mocked."""

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, event, select
from sqlalchemy.orm import Session
from test_form_reader import EXTENSION, Chrome, _app, _read  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.agents import Backend, FakeBackend
from applai.models import Application, StateChange
from applai.texts.capture import MAX_FIELDS

TAB, OTHER_TAB = 812, 900
NOON = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
URL = "https://jobs.lever.co/northwind/7c1e-data-engineer"  # its own form
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Northwind relie les entrepôts.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Northwind"},
}
PAGE = f'<script type="application/ld+json">{json.dumps(POSTING)}</script><p>Northwind</p>'


def _field(label: str, kind: str) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": [], "section": None}


FORM = [
    _field("Prénom", "text"),
    _field("Nom", "text"),
    _field("E-mail", "email"),
    _field("Téléphone", "phone"),
    _field("CV", "file"),
    _field("Pourquoi Northwind ?", "textarea"),
]
IDENTITY = [
    (0, "Prénom", "Jeanne"),
    (1, "Nom", "Dupont"),
    (2, "E-mail", "jeanne.dupont@example.org"),
    (3, "Téléphone", "+33 6 00 00 00 00"),
]
NO_FORM = [_field("Recevoir les offres par e-mail", "email")]  # an offer's page: no file field


@pytest.fixture
def engine(scanned_engine: Engine, tmp_path: Path) -> Engine:
    write_profile_without_cv_sources(tmp_path)
    return scanned_engine


def _client(tmp_path: Path, backend: Backend) -> TestClient:
    return TestClient(_app(tmp_path, backend, clock=lambda: NOON), base_url="http://127.0.0.1")


def _start(client: TestClient, code_fill: bool | None = True) -> int:
    """Start copilot on Northwind, with the start's code_fill, or without it when None."""
    body = {"url": URL, "html": PAGE, "tab_id": TAB, "language": "fr", "photo": "auto"}
    flag = {} if code_fill is None else {"code_fill": code_fill}
    started = client.post("/api/browser/copilot", json=body | flag, headers=EXTENSION)
    assert started.status_code == 202, started.text
    return started.json()["application_id"]


def _post(
    client: TestClient, aid: int, fields: list[dict[str, Any]] = FORM, tab: int = TAB, **read: Any
) -> Any:
    body = {"tab_id": tab, "url": URL, "fields": fields, "send": True, "google_sign_in": False}
    return client.post(f"/api/browser/code-fills/{aid}", json=body | read, headers=EXTENSION)


def _fills(answer: Any) -> list[tuple[int, str, str | list[str]]]:
    assert answer.status_code == 200, answer.text
    return [(a["field"], a["label"], a["value"]) for a in answer.json()["actions"]]


def _get(engine: Engine, aid: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, aid)


def _moves(engine: Engine, aid: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        rows = session.execute(
            select(StateChange.from_state, StateChange.to_state, StateChange.actor)
            .where(StateChange.application_id == aid)
            .order_by(StateChange.id)
        )
        return [(row.from_state, row.to_state, row.actor) for row in rows]


def _agents(backend: FakeBackend) -> list[str]:
    return [spec.name for spec in backend.specs]


CAPTURED = ("created", "form_captured", "form_capture")


def test_a_read_with_a_cv_field_is_captured_drafted_once_locked_and_answered_its_identity(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()  # Drafting finds no result: it fails, after its one start

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answer = _post(client, aid)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    application = _get(engine, aid)
    assert answer.json()["answer"] == "fill"
    assert _fills(answer) == IDENTITY  # no attach: the CV is round two's
    assert {a["kind"] for a in answer.json()["actions"]} == {"fill"}
    assert application.form_fields == [{k: v for k, v in f.items() if v is not None} for f in FORM]
    assert CAPTURED in _moves(engine, aid)
    assert application.read_in_chrome_at is None  # read by code, not by the form_reader
    assert _agents(backend) == ["drafting"]  # started once, and no form_reader
    assert application.lock_tab == TAB
    assert [(lock["application_id"], lock["tab_id"]) for lock in locks] == [(aid, TAB)]


def test_a_read_with_no_form_is_answered_agent_and_the_form_reader_reads_that_tab(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answer = _post(client, aid, NO_FORM)

    application = _get(engine, aid)
    assert (answer.status_code, answer.json()) == (200, {"answer": "agent", "actions": []})
    assert _agents(backend) == ["form_reader"]
    assert json.loads(backend.specs[0].input)["tab_id"] == TAB
    assert (application.state, application.form_fields) == ("created", None)


def test_a_form_the_form_reader_read_is_answered_agent_and_never_captured_again(
    tmp_path: Path, engine: Engine
):
    read = [{k: v for k, v in field.items() if k != "section"} for field in FORM]
    backend = Chrome(_read(*read))  # the start's form_reader reads the form; Drafting fails

    with _client(tmp_path, backend) as client:
        aid = _start(client, code_fill=None)
        answer = _post(client, aid)
        report = _report(client, aid, {0: "held"})  # its fill is the form_filler's

    assert (answer.status_code, answer.json()) == (200, {"answer": "agent", "actions": []})
    assert report.status_code == 409
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _get(engine, aid).read_in_chrome_at is not None
    assert _get(engine, aid).code_fill_reports is None
    assert _agents(backend) == ["form_reader", "drafting"]


def test_a_profile_applai_cannot_read_answers_500_stores_nothing_and_the_next_read_captures_once(
    tmp_path: Path, engine: Engine
):
    profile = (tmp_path / "profile.yaml").read_text(encoding="utf-8")
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        (tmp_path / "profile.yaml").write_text("identity: [", encoding="utf-8")
        broken = _post(client, aid)
        application = _get(engine, aid)
        assert (broken.status_code, application.state, application.form_fields) == (
            500,
            "created",
            None,
        )
        assert (application.lock_tab, _agents(backend)) == (None, [])
        (tmp_path / "profile.yaml").write_text(profile, encoding="utf-8")
        fixed = _post(client, aid)

    assert _fills(fixed) == IDENTITY
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _agents(backend) == ["drafting"]


TOO_MANY = [_field(f"Question {n}", "text") for n in range(MAX_FIELDS + 1)]


@pytest.mark.parametrize("refused", [TOO_MANY, [*FORM[:4], _field("Date de début", "date")]])
def test_a_read_applai_refuses_stores_nothing_and_the_right_read_after_captures_once(
    tmp_path: Path, engine: Engine, refused: list[dict[str, Any]]
):
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answer = _post(client, aid, refused)
        application = _get(engine, aid)
        assert (answer.status_code, application.state, application.form_fields) == (
            422,
            "created",
            None,
        )
        assert (application.lock_tab, _agents(backend)) == (None, [])
        right = _post(client, aid)
        again = _post(client, aid)

    assert _fills(right) == IDENTITY
    assert _fills(again) == IDENTITY  # nothing reported yet: all of it is left
    assert again.json()["answer"] == "fill"
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _agents(backend) == ["drafting"]


def test_an_application_taken_over_by_hand_is_refused_409_and_nothing_is_captured(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()
    with _client(tmp_path, backend) as client:
        aid = _start(client)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).by_hand_at = NOON
        answer = _post(client, aid)

    application = _get(engine, aid)
    assert answer.status_code == 409
    assert (application.state, application.form_fields, application.lock_tab) == (
        "created",
        None,
        None,
    )
    assert _agents(backend) == []


def test_a_post_from_another_tab_than_the_copilot_one_is_refused_409_and_stores_nothing(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome()) as client:
        aid = _start(client)
        other = _post(client, aid, tab=OTHER_TAB)
        application = _get(engine, aid)
        captured = _post(client, aid)

    assert (other.status_code, application.state, application.lock_tab) == (409, "created", None)
    assert _fills(captured) == IDENTITY
    assert _moves(engine, aid).count(CAPTURED) == 1


def _overlapping(client: TestClient, *calls: Callable[[], Any]) -> list[Any]:
    """Run calls at once, each pausing at its first read of an application until the others
    have read theirs: a call that reads only after another's commit goes on after 1 s."""
    met, seen = threading.Barrier(len(calls), timeout=1), set[int]()

    def reading(_: Any, __: Any, statement: str, *___: Any) -> None:
        if statement.startswith("SELECT applications.") and threading.get_ident() not in seen:
            seen.add(threading.get_ident())
            with suppress(threading.BrokenBarrierError):  # it read after another's commit
                met.wait()

    engine = client.app.state.engine  # type: ignore[attr-defined]
    event.listen(engine, "before_cursor_execute", reading)
    try:
        with ThreadPoolExecutor(len(calls)) as pool:
            return [future.result(30) for future in [pool.submit(call) for call in calls]]
    finally:
        event.remove(engine, "before_cursor_execute", reading)


def test_two_overlapping_reads_store_the_form_once_and_start_drafting_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        answers = _overlapping(client, lambda: _post(client, aid), lambda: _post(client, aid))

    assert [(a.json()["answer"], _fills(a)) for a in answers] == [("fill", IDENTITY)] * 2
    assert _moves(engine, aid).count(CAPTURED) == 1
    assert _agents(backend) == ["drafting"]


def _report(client: TestClient, aid: int, outcomes: dict[int, str], tab: int = TAB) -> Any:
    actions = [{"field": field, "outcome": outcome} for field, outcome in outcomes.items()]
    body = {"tab_id": tab, "actions": actions}
    return client.post(f"/api/browser/code-fills/{aid}/filled", json=body, headers=EXTENSION)


def test_after_a_report_the_next_post_sends_none_of_the_actions_that_hold_and_waits_while_drafting(
    tmp_path: Path, engine: Engine
):
    hold = threading.Event()
    backend = FakeBackend([], hold)  # Drafting runs until hold is set, then fails

    with _client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = _start(client)
        first = pool.submit(_post, client, aid)  # answered once Drafting ends
        try:
            assert backend.started.wait(10)
            held = _report(client, aid, {0: "held", 1: "held"})
            rest = _post(client, aid)
            _report(client, aid, {2: "held", 3: "not_held"})
            waiting = _post(client, aid)
        finally:
            hold.set()
        captured = first.result(30)
        done = _post(client, aid)

    assert (held.status_code, _fills(captured)) == (204, IDENTITY)
    assert (rest.json()["answer"], _fills(rest)) == ("fill", IDENTITY[2:])
    assert waiting.json() == {"answer": "wait", "actions": []}  # not_held: the form_filler's
    assert done.json() == {"answer": "done", "actions": []}  # Drafting failed: nothing is left
    reports = {"0": "held", "1": "held", "2": "held", "3": "not_held"}
    assert _get(engine, aid).code_fill_reports == reports
    assert _agents(backend) == ["drafting"]


def test_a_report_naming_a_field_with_no_known_action_is_refused_422_and_nothing_is_kept(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, FakeBackend([])) as client:
        aid = _start(client)
        _post(client, aid)
        refused = _report(client, aid, {0: "held", 4: "held"})  # the CV: round two's
        kept = _get(engine, aid).code_fill_reports
        right = _report(client, aid, {0: "held"})
        left = _post(client, aid)

    assert (refused.status_code, kept) == (422, dict())
    assert right.status_code == 204
    assert _fills(left) == IDENTITY[1:]


def test_two_overlapping_reports_on_different_fields_are_both_kept(tmp_path: Path, engine: Engine):
    with _client(tmp_path, FakeBackend([])) as client:
        aid = _start(client)
        _post(client, aid)
        answers = _overlapping(
            client,
            lambda: _report(client, aid, {0: "held", 1: "option_missing"}),
            lambda: _report(client, aid, {2: "held", 3: "not_held"}),
        )

    assert [answer.status_code for answer in answers] == [204, 204]
    reports = {"0": "held", "1": "option_missing", "2": "held", "3": "not_held"}
    assert _get(engine, aid).code_fill_reports == reports


@pytest.mark.parametrize(("code_fill", "agents"), [(True, []), (False, ["form_reader"])])
def test_a_start_with_code_fill_starts_no_form_reader_and_one_without_it_does(
    tmp_path: Path, engine: Engine, code_fill: bool, agents: list[str]
):
    backend = Chrome(_read(error="chrome_not_connected"))

    with _client(tmp_path, backend) as client:
        aid = _start(client, code_fill)

    assert _agents(backend) == agents
    assert _get(engine, aid).state == "created"


def test_a_report_from_another_tab_than_the_copilot_one_is_refused_409_and_nothing_is_kept(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, FakeBackend([])) as client:
        aid = _start(client)
        _post(client, aid)
        other = _report(client, aid, {0: "held"}, tab=OTHER_TAB)
        kept = _get(engine, aid).code_fill_reports
        right = _report(client, aid, {0: "held"})

    assert (other.status_code, kept, right.status_code) == (409, dict(), 204)
    assert _get(engine, aid).code_fill_reports == {"0": "held"}


def test_a_form_stored_with_no_chrome_read_that_code_never_read_is_answered_agent(
    tmp_path: Path, engine: Engine
):
    read = [{k: v for k, v in field.items() if k != "section"} for field in FORM]
    with _client(tmp_path, Chrome(_read(*read))) as client:
        aid = _start(client, code_fill=None)  # the form_reader stored the form
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = None
        answer = _post(client, aid)
        report = _report(client, aid, {0: "held"})

    assert (answer.json()["answer"], report.status_code) == ("agent", 409)
    assert _get(engine, aid).code_fill_reports is None


def test_a_code_fill_retry_after_a_failed_form_reader_clears_its_error(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome(_read(error="chrome_not_connected"))) as client:
        aid = _start(client, code_fill=None)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).form_agent_error = "form_agent_failed"
        _start(client, code_fill=True)

    assert _get(engine, aid).form_agent_error is None


SIGN_IN = "https://northwind.wd3.myworkdayjobs.com/fr-FR/Careers/job/Data-Engineer_R1/apply"
BY_EMAIL = [_field("Adresse e-mail", "email"), _field("Mot de passe", "password")]


def _google(client: TestClient, aid: int, tab: int = TAB) -> Any:
    body = {"tab_id": tab}
    return client.post(f"/api/browser/code-fills/{aid}/google", json=body, headers=EXTENSION)


def _signing_in(client: TestClient) -> bool:
    status = client.get("/api/browser/copilot", params={"url": URL}, headers=EXTENSION)
    return status.json()["sign_in"]


def test_a_google_sign_in_is_answered_google_once_then_sign_in_and_the_form_after_it_filled(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _start(client)
        google = _post(client, aid, [], url=SIGN_IN, google_sign_in=True)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()
        clicked = _google(client, aid)
        still = _post(client, aid, [], url=SIGN_IN, google_sign_in=True)
        signing_in = _signing_in(client)
        twice = _google(client, aid)
        by_email = _post(client, aid, BY_EMAIL, url=SIGN_IN)
        form = _post(client, aid)
        signed_in = _signing_in(client)

    assert google.json() == {"answer": "google", "actions": []}
    assert [(lock["tab_id"], lock.get("copilot")) for lock in locks] == [(TAB, True)]
    assert (clicked.status_code, twice.status_code) == (204, 409)
    assert (still.json()["answer"], by_email.json()["answer"], signing_in) == (
        "sign_in",
        "sign_in",
        True,
    )
    assert (_fills(form), signed_in) == (IDENTITY, False)  # no click from the candidate
    assert _agents(backend) == ["drafting"]  # no form_reader on a sign-in page
    assert _moves(engine, aid).count(CAPTURED) == 1


def test_a_google_control_gone_before_the_click_moves_nothing_and_the_next_read_decides_again(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome()) as client:
        aid = _start(client)
        first = _post(client, aid, [], url=SIGN_IN, google_sign_in=True)  # gone: no /google
        again = _post(client, aid, [], url=SIGN_IN, google_sign_in=True)

    application = _get(engine, aid)
    assert [first.json()["answer"], again.json()["answer"]] == ["google", "google"]
    assert (application.state, application.copilot_google_at) == ("created", None)


def test_a_google_click_reported_from_another_tab_is_refused_409_and_nothing_is_kept(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome()) as client:
        aid = _start(client)
        _post(client, aid, [], url=SIGN_IN, google_sign_in=True)
        other = _google(client, aid, tab=OTHER_TAB)
        kept = _get(engine, aid).copilot_google_at
        again = _post(client, aid, [], url=SIGN_IN, google_sign_in=True)

    assert (other.status_code, kept, again.json()["answer"]) == (409, None, "google")


def test_two_overlapping_google_clicks_are_kept_once_and_the_second_is_refused(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome()) as client:
        aid = _start(client)
        _post(client, aid, [], url=SIGN_IN, google_sign_in=True)
        answers = _overlapping(client, lambda: _google(client, aid), lambda: _google(client, aid))

    assert sorted(answer.status_code for answer in answers) == [204, 409]
    assert _get(engine, aid).copilot_google_at is not None
