"""Code fill, round one (ADR 0019): the form the extension reads in a copilot tab is captured, and
the fields code knows without a model are planned. In the real app on a real database; the
models are mocked."""

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import EXTENSION, Chrome, form_read, get_application
from code_filling import (
    ALL_HELD,
    FILLED,
    FORM,
    IDENTITY,
    IDENTITY_HELD,
    NO_FORM,
    NOON,
    OTHER_TAB,
    PLANNED,
    TAB,
    URL,
    WHEN,
    WHEN_TEXT,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    fill_actions,
    filler_inputs,
    overlapping_calls,
    planned_application,
    post_form,
    read_field,
    read_locks,
    report_fills,
    start_code_fill,
    state_moves,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentResult, FakeBackend, Usage
from applai.control import supervisor
from applai.models import Application
from applai.texts.capture import MAX_FIELDS

CAPTURED = ("created", "form_captured", "form_capture")


def test_a_read_with_a_cv_field_is_captured_drafted_once_locked_and_answered_its_identity(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()  # Drafting finds no result: it fails, after its one start

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        answer = post_form(client, aid)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()

    application = get_application(engine, aid)
    assert answer.json()["answer"] == "fill"
    assert fill_actions(answer) == IDENTITY  # no attach: the CV is round two's
    assert {a["kind"] for a in answer.json()["actions"]} == {"fill"}
    assert application.form_fields == [{k: v for k, v in f.items() if v is not None} for f in FORM]
    assert CAPTURED in state_moves(engine, aid)
    assert application.read_in_chrome_at is None  # read by code, not by the form_reader
    assert agent_names(backend) == ["drafting"]  # started once, and no form_reader
    assert application.lock_tab == TAB
    assert [(lock["application_id"], lock["tab_id"]) for lock in locks] == [(aid, TAB)]


def test_a_read_with_no_form_is_answered_agent_and_the_form_reader_reads_that_tab(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(form_read(error="chrome_not_connected"))

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        answer = post_form(client, aid, NO_FORM)

    application = get_application(engine, aid)
    assert (answer.status_code, answer.json()) == (200, {"answer": "agent", "actions": []})
    assert agent_names(backend) == ["form_reader"]
    assert json.loads(backend.specs[0].input)["tab_id"] == TAB
    assert (application.state, application.form_fields) == ("created", None)


def test_a_form_the_form_reader_read_is_answered_agent_and_never_captured_again(
    tmp_path: Path, engine: Engine
):
    read = [{k: v for k, v in field.items() if k != "section"} for field in FORM]
    backend = Chrome(form_read(*read))  # the start's form_reader reads the form; Drafting fails

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client, code_fill=None)
        answer = post_form(client, aid)
        report = report_fills(client, aid, {0: "held"})  # its fill is the form_filler's

    assert (answer.status_code, answer.json()) == (200, {"answer": "agent", "actions": []})
    assert report.status_code == 409
    assert state_moves(engine, aid).count(CAPTURED) == 1
    assert get_application(engine, aid).read_in_chrome_at is not None
    assert get_application(engine, aid).code_fill_reports is None
    assert agent_names(backend) == ["form_reader", "drafting"]


def test_a_profile_applai_cannot_read_answers_500_stores_nothing_and_the_next_read_captures_once(
    tmp_path: Path, engine: Engine
):
    profile = (tmp_path / "profile.yaml").read_text(encoding="utf-8")
    backend = Chrome()

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        (tmp_path / "profile.yaml").write_text("identity: [", encoding="utf-8")
        broken = post_form(client, aid)
        application = get_application(engine, aid)
        assert (broken.status_code, application.state, application.form_fields) == (
            500,
            "created",
            None,
        )
        assert (application.lock_tab, agent_names(backend)) == (None, [])
        (tmp_path / "profile.yaml").write_text(profile, encoding="utf-8")
        fixed = post_form(client, aid)

    assert fill_actions(fixed) == IDENTITY
    assert state_moves(engine, aid).count(CAPTURED) == 1
    assert agent_names(backend) == ["drafting"]


TOO_MANY = [read_field(f"Question {n}", "text") for n in range(MAX_FIELDS + 1)]


@pytest.mark.parametrize("refused", [TOO_MANY, [*FORM[:4], read_field("Date de début", "date")]])
def test_a_read_applai_refuses_stores_nothing_and_the_right_read_after_captures_once(
    tmp_path: Path, engine: Engine, refused: list[dict[str, Any]]
):
    backend = Chrome()

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        answer = post_form(client, aid, refused)
        application = get_application(engine, aid)
        assert (answer.status_code, application.state, application.form_fields) == (
            422,
            "created",
            None,
        )
        assert (application.lock_tab, agent_names(backend)) == (None, [])
        right = post_form(client, aid)
        again = post_form(client, aid)

    assert fill_actions(right) == IDENTITY
    assert fill_actions(again) == IDENTITY  # nothing reported yet: all of it is left
    assert again.json()["answer"] == "fill"
    assert state_moves(engine, aid).count(CAPTURED) == 1
    assert agent_names(backend) == ["drafting"]


def test_an_application_taken_over_by_hand_is_refused_409_and_nothing_is_captured(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()
    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).by_hand_at = NOON
        answer = post_form(client, aid)

    application = get_application(engine, aid)
    assert answer.status_code == 409
    assert (application.state, application.form_fields, application.lock_tab) == (
        "created",
        None,
        None,
    )
    assert agent_names(backend) == []


def test_a_post_from_another_tab_than_the_copilot_one_is_refused_409_and_stores_nothing(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        other = post_form(client, aid, tab=OTHER_TAB)
        application = get_application(engine, aid)
        captured = post_form(client, aid)

    assert (other.status_code, application.state, application.lock_tab) == (409, "created", None)
    assert fill_actions(captured) == IDENTITY
    assert state_moves(engine, aid).count(CAPTURED) == 1


def test_two_overlapping_reads_store_the_form_once_and_start_drafting_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        answers = overlapping_calls(
            client, lambda: post_form(client, aid), lambda: post_form(client, aid)
        )

    assert [(a.json()["answer"], fill_actions(a)) for a in answers] == [("fill", IDENTITY)] * 2
    assert state_moves(engine, aid).count(CAPTURED) == 1
    assert agent_names(backend) == ["drafting"]


def test_after_a_report_the_next_post_sends_none_of_the_actions_that_hold_and_waits_while_drafting(
    tmp_path: Path, engine: Engine
):
    hold = threading.Event()
    backend = FakeBackend([], hold)  # Drafting runs until hold is set, then fails

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = start_code_fill(client)
        first = pool.submit(post_form, client, aid)  # answered once Drafting ends
        try:
            assert backend.started.wait(10)
            held = report_fills(client, aid, {0: "held", 1: "held"})
            rest = post_form(client, aid)
            report_fills(client, aid, {2: "held", 3: "not_held"})
            waiting = post_form(client, aid)
        finally:
            hold.set()
        captured = first.result(30)
        done = post_form(client, aid)

    assert (held.status_code, fill_actions(captured)) == (204, IDENTITY)
    assert (rest.json()["answer"], fill_actions(rest)) == ("fill", IDENTITY[2:])
    assert waiting.json() == {"answer": "wait", "actions": []}  # not_held: the form_filler's
    assert done.json() == {"answer": "done", "actions": []}  # Drafting failed: nothing is left
    reports = {"1:0": "held", "1:1": "held", "1:2": "held", "1:3": "not_held"}
    assert get_application(engine, aid).code_fill_reports == reports
    assert agent_names(backend) == ["drafting"]


def test_a_report_naming_a_field_with_no_known_action_is_refused_422_and_nothing_is_kept(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, FakeBackend([])) as client:
        aid = start_code_fill(client)
        post_form(client, aid)
        refused = report_fills(client, aid, {0: "held", 4: "held"})  # the CV: round two's
        kept = get_application(engine, aid).code_fill_reports
        right = report_fills(client, aid, {0: "held"})
        left = post_form(client, aid)

    assert (refused.status_code, kept) == (422, dict())
    assert right.status_code == 204
    assert fill_actions(left) == IDENTITY[1:]


def test_two_overlapping_reports_on_different_fields_are_both_kept(tmp_path: Path, engine: Engine):
    with code_fill_client(tmp_path, FakeBackend([])) as client:
        aid = start_code_fill(client)
        post_form(client, aid)
        answers = overlapping_calls(
            client,
            lambda: report_fills(client, aid, {0: "held", 1: "option_missing"}),
            lambda: report_fills(client, aid, {2: "held", 3: "not_held"}),
        )

    assert [answer.status_code for answer in answers] == [204, 204]
    reports = {"1:0": "held", "1:1": "option_missing", "1:2": "held", "1:3": "not_held"}
    assert get_application(engine, aid).code_fill_reports == reports


@pytest.mark.parametrize(("code_fill", "agents"), [(True, []), (False, ["form_reader"])])
def test_a_start_with_code_fill_starts_no_form_reader_and_one_without_it_does(
    tmp_path: Path, engine: Engine, code_fill: bool, agents: list[str]
):
    backend = Chrome(form_read(error="chrome_not_connected"))

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client, code_fill)

    assert agent_names(backend) == agents
    assert get_application(engine, aid).state == "created"


def test_a_report_from_another_tab_than_the_copilot_one_is_refused_409_and_nothing_is_kept(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, FakeBackend([])) as client:
        aid = start_code_fill(client)
        post_form(client, aid)
        other = report_fills(client, aid, {0: "held"}, tab=OTHER_TAB)
        kept = get_application(engine, aid).code_fill_reports
        right = report_fills(client, aid, {0: "held"})

    assert (other.status_code, kept, right.status_code) == (409, dict(), 204)
    assert get_application(engine, aid).code_fill_reports == {"1:0": "held"}


def test_a_form_stored_with_no_chrome_read_that_code_never_read_is_answered_agent(
    tmp_path: Path, engine: Engine
):
    read = [{k: v for k, v in field.items() if k != "section"} for field in FORM]
    with code_fill_client(tmp_path, Chrome(form_read(*read))) as client:
        aid = start_code_fill(client, code_fill=None)  # the form_reader stored the form
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = None
        answer = post_form(client, aid)
        report = report_fills(client, aid, {0: "held"})

    assert (answer.json()["answer"], report.status_code) == ("agent", 409)
    assert get_application(engine, aid).code_fill_reports is None


# Round two: the plan, once Drafting and Filling end.
CONTRACT = read_field("Type de contrat", "select") | {"options": ["CDI", "CDD"]}


def test_a_planned_form_is_answered_its_answers_and_its_cv_with_the_url_that_serves_it(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = planned_application(client, engine)
        report_fills(client, aid, IDENTITY_HELD)
        answer = post_form(client, aid, PLANNED)
        url = f"/api/applications/{aid}/files/cv"
        served = client.get(url)

    assert answer.json()["answer"] == "fill"
    assert fill_actions(answer) == [
        (4, "CV", url),
        (5, "Pourquoi Northwind ?", WHY_TEXT),
        (6, WHEN["label"], WHEN_TEXT),
    ]
    assert [a["kind"] for a in answer.json()["actions"]] == ["attach", "fill", "fill"]
    assert (served.status_code, served.content) == (200, b"%PDF-1.4 fictional CV of Jeanne Dupont")


def test_a_report_where_every_action_holds_stores_the_fields_moves_to_filled_and_reviews_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers())  # Review finds no result: it fails, after its one start

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        report = report_fills(client, aid, ALL_HELD)
        read_locks(client)
        after = post_form(client, aid, PLANNED)

    application = get_application(engine, aid)
    assert report.status_code == 204
    assert state_moves(engine, aid).count(FILLED) == 1
    assert application.fill_count == 1
    assert application.filled_fields == [
        {"field": i, "value": value, "file": None, "unfilled": None} for i, _, value in IDENTITY
    ] + [
        {"field": 4, "value": None, "file": ["CV_Jeanne_Dupont.pdf"], "unfilled": None},
        {"field": 5, "value": WHY_TEXT, "file": None, "unfilled": None},
        {"field": 6, "value": WHEN_TEXT, "file": None, "unfilled": None},
    ]
    assert not (tmp_path / "applications" / str(aid) / "filled.png").exists()
    assert agent_names(backend) == ["drafting", "drafting_judge", "review"]  # no form_filler
    assert after.json() == {"answer": "done", "actions": []}


def test_an_action_not_held_and_a_pick_not_held_are_all_the_form_filler_is_given(
    tmp_path: Path, engine: Engine
):
    pick = {"7": {"options": ["CDI"], "rests_on": "targets"}}  # the choice_picker's
    picked = AgentResult(output={"choices": pick}, usage=Usage(model="claude-sonnet-5-5"))
    backend = Chrome(*drafted_answers(), picked)  # the form_filler finds no result: it fails

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine, [*PLANNED, CONTRACT])
        report = report_fills(client, aid, ALL_HELD | {5: "not_held", 7: "option_missing"})
        state = get_application(engine, aid).state
        read_locks(client)

    assert (report.status_code, state) == (204, "answers_checked")
    [sent] = filler_inputs(backend)
    assert sent["actions"] == [
        {"field": 5, "label": "Pourquoi Northwind ?", "kind": "fill", "value": WHY_TEXT},
        {"field": 7, "label": CONTRACT["label"], "kind": "choose", "value": ["CDI"]},
    ]
    assert "choices" not in sent  # picked as it was planned
    assert FILLED not in state_moves(engine, aid)


def test_no_form_filler_starts_on_a_form_code_read_before_code_reported_its_plan(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        read_locks(client)
        report_fills(client, aid, IDENTITY_HELD)  # round one's report: the plan's is not in yet
        read_locks(client)
        before = filler_inputs(backend)
        report_fills(client, aid, {4: "held", 5: "held", 6: "option_missing"})
        read_locks(client)

    assert before == []
    assert [sent["actions"][0]["field"] for sent in filler_inputs(backend)] == [6]


def test_a_report_naming_a_field_the_plan_does_not_have_is_refused_and_the_right_one_moves_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        refused = report_fills(client, aid, ALL_HELD | {7: "held"})
        application = get_application(engine, aid)
        right = report_fills(client, aid, ALL_HELD)

    assert refused.status_code == 422
    assert (application.state, application.code_fill_reports) == ("answers_checked", {})
    assert application.filled_fields is None
    assert right.status_code == 204
    assert state_moves(engine, aid).count(FILLED) == 1
    assert agent_names(backend).count("review") == 1


def test_two_overlapping_reports_where_every_action_holds_move_it_once_and_review_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        answers = overlapping_calls(
            client,
            lambda: report_fills(client, aid, ALL_HELD),
            lambda: report_fills(client, aid, ALL_HELD),
        )

    application = get_application(engine, aid)
    assert [answer.status_code for answer in answers] == [204, 204]
    assert state_moves(engine, aid).count(FILLED) == 1
    assert application.fill_count == 1
    assert application.code_fill_reports == {f"1:{i}": "held" for i in ALL_HELD}
    assert agent_names(backend).count("review") == 1


def test_a_profile_applai_cannot_read_at_the_last_report_answers_500_and_its_retry_moves_once(
    tmp_path: Path, engine: Engine
):
    profile = (tmp_path / "profile.yaml").read_text(encoding="utf-8")
    backend = Chrome(*drafted_answers())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        (tmp_path / "profile.yaml").write_text("identity: [", encoding="utf-8")
        broken = report_fills(client, aid, ALL_HELD)
        application = get_application(engine, aid)
        (tmp_path / "profile.yaml").write_text(profile, encoding="utf-8")
        retried = report_fills(client, aid, ALL_HELD)

    assert broken.status_code == 500
    assert (application.state, application.code_fill_reports) == ("answers_checked", {})
    assert retried.status_code == 204
    assert state_moves(engine, aid).count(FILLED) == 1
    assert agent_names(backend).count("review") == 1


def test_a_reopened_form_is_no_code_first_fill_its_new_plan_is_all_the_form_fillers(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers())

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        report_fills(client, aid, ALL_HELD | {5: "not_held"})
        reopened = client.post(f"/api/applications/{aid}/reopen-answers")

    application = get_application(engine, aid)
    assert (reopened.status_code, application.state) == (204, "drafted")
    assert application.code_fill_reports is None
    assert not application.code_read


RETRIES: dict[str, Callable[[TestClient, int], Any]] = {
    "retry": lambda client, aid: client.post(f"/api/applications/{aid}/fill"),
    "supervisor": lambda client, _: supervisor.tick(
        client.app.state.engine,  # type: ignore[attr-defined]
        client.app.state.data_dir,  # type: ignore[attr-defined]
        client.app.state.watch.runner,  # type: ignore[attr-defined]
        lambda: datetime.now(UTC) + timedelta(minutes=3),
    ),
    "copilot": lambda client, _: start_code_fill(client),
}


@pytest.mark.parametrize("retry", RETRIES)
def test_a_form_planned_again_after_a_fill_error_is_no_code_first_fill_the_form_filler_fills_all(
    tmp_path: Path, engine: Engine, retry: str
):
    backend = Chrome(
        *drafted_answers()
    )  # the form_filler finds no result: it fails, after its start

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        report_fills(client, aid, ALL_HELD | {5: "not_held"})
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).fill_error = "fill_not_filled"  # a retried one
        RETRIES[retry](client, aid)
        application = get_application(engine, aid)
        read_locks(client)

    assert (application.state, application.fill_error) == ("answers_checked", None)
    assert (application.fill_plan is not None, application.code_fill_reports) == (True, None)
    [sent] = filler_inputs(backend)
    assert [action["field"] for action in sent["actions"]] == list(range(7))


def test_a_code_fill_retry_after_a_failed_form_reader_clears_its_error(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome(form_read(error="chrome_not_connected"))) as client:
        aid = start_code_fill(client, code_fill=None)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).form_agent_error = "form_agent_failed"
        start_code_fill(client, code_fill=True)

    assert get_application(engine, aid).form_agent_error is None


SIGN_IN = "https://northwind.wd3.myworkdayjobs.com/fr-FR/Careers/job/Data-Engineer_R1/apply"
BY_EMAIL = [read_field("Adresse e-mail", "email"), read_field("Mot de passe", "password")]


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

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        google = post_form(client, aid, [], url=SIGN_IN, google_sign_in=True)
        locks = client.get("/api/browser/locks", headers=EXTENSION).json()
        clicked = _google(client, aid)
        still = post_form(client, aid, [], url=SIGN_IN, google_sign_in=True)
        signing_in = _signing_in(client)
        twice = _google(client, aid)
        by_email = post_form(client, aid, BY_EMAIL, url=SIGN_IN)
        form = post_form(client, aid)
        signed_in = _signing_in(client)

    assert google.json() == {"answer": "google", "actions": []}
    assert [(lock["tab_id"], lock.get("copilot")) for lock in locks] == [(TAB, True)]
    assert (clicked.status_code, twice.status_code) == (204, 409)
    assert (still.json()["answer"], by_email.json()["answer"], signing_in) == (
        "sign_in",
        "sign_in",
        True,
    )
    assert (fill_actions(form), signed_in) == (IDENTITY, False)  # no click from the candidate
    assert agent_names(backend) == ["drafting"]  # no form_reader on a sign-in page
    assert state_moves(engine, aid).count(CAPTURED) == 1


def test_a_google_control_gone_before_the_click_moves_nothing_and_the_next_read_decides_again(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        first = post_form(client, aid, [], url=SIGN_IN, google_sign_in=True)  # gone: no /google
        again = post_form(client, aid, [], url=SIGN_IN, google_sign_in=True)

    application = get_application(engine, aid)
    assert [first.json()["answer"], again.json()["answer"]] == ["google", "google"]
    assert (application.state, application.copilot_google_at) == ("created", None)


def test_a_google_click_reported_from_another_tab_is_refused_409_and_nothing_is_kept(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        post_form(client, aid, [], url=SIGN_IN, google_sign_in=True)
        other = _google(client, aid, tab=OTHER_TAB)
        kept = get_application(engine, aid).copilot_google_at
        again = post_form(client, aid, [], url=SIGN_IN, google_sign_in=True)

    assert (other.status_code, kept, again.json()["answer"]) == (409, None, "google")


def test_two_overlapping_google_clicks_are_kept_once_and_the_second_is_refused(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        post_form(client, aid, [], url=SIGN_IN, google_sign_in=True)
        answers = overlapping_calls(
            client, lambda: _google(client, aid), lambda: _google(client, aid)
        )

    assert sorted(answer.status_code for answer in answers) == [204, 409]
    assert get_application(engine, aid).copilot_google_at is not None
