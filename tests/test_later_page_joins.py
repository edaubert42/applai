"""A page with required questions the form_filler met past the page read (#1333): it joins the form,
its answers are drafted at its own gate, and the whole form is filled again. The real app, SQLite
and hook; the models are mocked."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import NO_PROBLEM, TAB, USAGE, ask_for_fills, fill_client, opens_its_tab
from chrome_filling import plan_fill as plan
from chrome_reading import EXTENSION, NAME, WHY, Chrome, add_application, get_application
from chrome_reading import engine as engine  # fixture
from chrome_refilling import fill_again
from demo_cv import demo_cv_sources
from fastapi.testclient import TestClient
from later_pages import WHY_TEXT, check_answers, states, step_1_checked
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind
from applai.headline import suggested
from applai.models import AgentRun, Application, DraftAnswer
from applai.orchestrator import move

pytestmark = pytest.mark.usefixtures("profile_with_cv")

type Field = dict[str, Any]


@pytest.fixture
def application_id(engine: Engine) -> int:
    return step_1_checked(engine)


def _field(label: str, kind: str, *options: str, required: bool = True, page: int = 2) -> Field:
    asked = {"label": label, "type": kind, "required": required}
    return {**asked, "options": list(options), "page": page}


LEVEL = _field("Niveau d'anglais", "select", "Débutant", "Courant")
TEAM = _field("Quelle équipe vous attire ?", "textarea")
CONSENT = _field("J'accepte la politique de confidentialité", "checkbox")
CITY = _field("Ville", "text", required=False)
PAGE_2 = [LEVEL, TEAM, CONSENT, CITY]  # fields 2 to 5 once joined
LICENCE = _field("Permis B", "select", "Oui", "Non", page=3)
STEP_1 = [{**NAME, "page": 1}, {**WHY, "page": 1}]
TEAM_TEXT = "L'équipe data, pour ses prévisions."
FLUENT = {"options": ["Courant"], "rests_on": "base_answers"}
YES = {"options": ["Oui"], "rests_on": "base_answers"}
SENT_BACK = ["reviewed", "form_captured", "drafted"]
LEFT: Field = {"failed": None, "done": ("ok", []), "cut": ("running", None), "late": ("ok", None)}


def _filled(*unread: Field, values: tuple[Any, ...] = (), **picks: Any) -> AgentResult:
    """The form_filler's run: step 1 filled, then the values of the fields after it, its picks
    (choices) when choice fields were sent, and the fields it met on pages it was sent none of."""
    shown = enumerate(["Jeanne Dupont", WHY_TEXT, *values])
    fields = [{"field": i, "value": v, "file": None, "unfilled": None} for i, v in shown]
    output = {"fields": fields, "error": None, "unread_fields": list(unread), **picks}
    return AgentResult(output=output, usage=USAGE)


def _drafted(index: int = 3, missing: bool = False) -> list[AgentResult]:
    """Drafting's run on the page's question, then the judge's; one no fact answers has none."""
    text = [{"text": TEAM_TEXT, "facts": ["F1"]}]
    answer = {"missing": "Les faits ne citent aucune équipe."} if missing else text
    drafted = AgentResult(output={"answers": {str(index): answer}}, usage=USAGE)
    judged = AgentResult(output={"verdicts": [{"supported": True, "reason": None}]}, usage=USAGE)
    return [drafted] if missing else [drafted, judged]


def _down(agent: str) -> AgentError:
    return AgentError(agent, FailureKind.TIMEOUT)


FILLED = _filled(values=("Courant", TEAM_TEXT, [CONSENT["label"]], "Lyon"), choices={"2": FLUENT})
LEVEL_FILLED = _filled(values=("Courant",), choices={"2": FLUENT})


class _Models(Chrome):
    """The models, where meanwhile runs once, during the next Review's run."""

    meanwhile: Callable[[], None] | None = None

    def run(self, spec: AgentSpec) -> AgentResult:
        result = super().run(spec)
        if spec.name == "review" and (meanwhile := self.meanwhile):
            self.meanwhile = None
            meanwhile()
        return result


def _models(engine: Engine, *results: AgentResult | Exception) -> _Models:
    return _Models(*results, during=opens_its_tab(engine))


def _fill(client: TestClient, application_id: int, ask: Callable[..., int] = plan) -> None:
    """The form is planned, or asked to be filled again, and filled, then what follows runs."""
    ask(client, application_id)
    ask_for_fills(client)


def _reviewed(engine: Engine, application_id: int) -> tuple[str, list[tuple[str, str]]]:
    """The application's state, and each problem Review found: its field and its message."""
    app = get_application(engine, application_id)
    return app.state, [(p["field"], p["message"]) for p in app.review_problems or []]


def test_a_required_page_joins_is_answered_at_its_own_gate_and_the_whole_form_is_filled(
    tmp_path: Path, engine: Engine, application_id: int
):
    demo_cv_sources(tmp_path, "fr", "en")
    first = [_filled(*PAGE_2, LICENCE), NO_PROBLEM, *_drafted()]
    backend = _models(engine, *first, FILLED, NO_PROBLEM)

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
        joined = get_application(engine, application_id)
        gate = client.get(f"/api/applications/{application_id}/draft").json()
        checked = check_answers(client, application_id)
        ask_for_fills(client)

    filled = ["form_filler", "review"]  # and no CV tailored
    assert [s.name for s in backend.specs] == [*filled, "drafting", "drafting_judge", *filled]
    assert (gate["cv_changes"], gate["cv_photo"]) == ([], None)
    assert joined.form_fields == [*STEP_1, *PAGE_2]
    assert (joined.state, joined.unread_fields) == ("drafted", [LICENCE])
    assert states(engine, application_id)[:4] == ["filled", *SENT_BACK]
    assert [q["field"] for q in json.loads(backend.specs[2].input)["questions"]] == [3]
    assert checked == [(3, "question")]  # no answer of page 1
    sent = json.loads(backend.specs[4].input)
    entered = {0: "Jeanne Dupont", 1: WHY_TEXT, 3: TEAM_TEXT, 4: [CONSENT["label"]], 5: "Lyon"}
    assert {a["field"]: a["value"] for a in sent["actions"]} == entered
    assert sent["choices"] == [2]
    assert _reviewed(engine, application_id) == ("reviewed", [])


@pytest.mark.parametrize("again", [False, True], ids=["filled once", "filled again in Review"])
def test_a_third_page_joins_in_its_turn_and_a_gate_with_nothing_to_decide_is_passed(
    tmp_path: Path, engine: Engine, application_id: int, again: bool
):
    second = _filled(LICENCE, values=("Courant",), choices={"2": FLUENT})
    third = _filled(values=("Courant", "Oui"), choices={"2": FLUENT, "3": YES})
    seconds = [second, NO_PROBLEM] + [LEVEL_FILLED, NO_PROBLEM] * again  # page 3 not listed again
    backend = _models(engine, _filled(LEVEL), NO_PROBLEM, *seconds, third, NO_PROBLEM)

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
        gates = [check_answers(client, application_id)]
        backend.meanwhile = (lambda: _fill(client, application_id, fill_again)) if again else None
        ask_for_fills(client)
        joined = get_application(engine, application_id)
        gates.append(check_answers(client, application_id))
        ask_for_fills(client)

    assert gates == [[], []]  # « Valider les réponses » alone, and no Drafting run
    assert [s.name for s in backend.specs] == ["form_filler", "review"] * (3 + again)
    assert (joined.state, joined.form_fields) == ("drafted", [*STEP_1, LEVEL, LICENCE])
    assert _reviewed(engine, application_id) == ("reviewed", [])


@pytest.mark.parametrize("values", [(None,), ()], ids=["left empty", "not reported"])
def test_a_field_of_the_page_left_empty_blocks_and_the_page_is_not_sent_back(
    tmp_path: Path, engine: Engine, application_id: int, values: tuple[Any, ...]
):
    empty = _filled(values=values, choices={"2": {"options": None, "rests_on": None}})
    backend = _models(engine, _filled(LEVEL), NO_PROBLEM, empty, NO_PROBLEM)

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
        check_answers(client, application_id)
        ask_for_fills(client)
        refused = client.post(f"/api/applications/{application_id}/form-checked", json={})

    assert _reviewed(engine, application_id) == ("reviewed", [(LEVEL["label"], "required_empty")])
    assert refused.status_code == 409
    assert states(engine, application_id).count("form_captured") == 1


def test_an_optional_page_before_the_one_that_joins_stays_unread_with_its_warning(
    tmp_path: Path, engine: Engine, application_id: int
):
    again = _filled(CITY, values=("Oui",), choices={"2": YES})  # page 2 met again on the way
    backend = _models(engine, _filled(CITY, LICENCE), NO_PROBLEM, again, NO_PROBLEM)

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
        joined = get_application(engine, application_id)
        check_answers(client, application_id)
        ask_for_fills(client)

    assert (joined.form_fields, joined.unread_fields) == ([*STEP_1, LICENCE], [CITY])
    assert get_application(engine, application_id).unread_fields == [CITY]
    assert _reviewed(engine, application_id) == ("reviewed", [(CITY["label"], "unread_field:2")])


def test_neither_an_entry_in_error_nor_a_copilot_applications_page_joins(
    tmp_path: Path, engine: Engine, application_id: int
):
    entry = {**LEVEL, "error": "Champ obligatoire"}
    now = datetime.now(UTC).replace(tzinfo=None)
    taken: Field = {"read_in_chrome_at": now, "copilot_at": now, "copilot_tab_id": TAB}
    copilot = add_application(engine, state="answers_checked", form_fields=[NAME, WHY], **taken)
    backend = _models(engine, _filled(LEVEL), NO_PROBLEM, _filled(entry), NO_PROBLEM)

    with fill_client(tmp_path, backend) as client:
        _fill(client, copilot)
        _fill(client, application_id)

    kept = [get_application(engine, i) for i in (copilot, application_id)]
    assert [a.form_fields for a in kept] == [[NAME, WHY]] * 2
    assert [a.unread_fields for a in kept] == [[LEVEL], [entry]]
    assert _reviewed(engine, copilot) == ("filled", [(LEVEL["label"], "unread_field:2")])
    assert _reviewed(engine, application_id) == ("reviewed", [(LEVEL["label"], "site_entry_error")])


def test_each_step_that_fails_is_shown_and_its_retry_joins_and_drafts_the_page_once(
    tmp_path: Path, engine: Engine, application_id: int
):
    joins = [_filled(*PAGE_2), _down("review"), NO_PROBLEM, _down("drafting"), *_drafted()]
    backend = _models(engine, *joins, _down("form_filler"), FILLED, NO_PROBLEM)
    path = f"/api/applications/{application_id}"

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
        unreviewed = get_application(engine, application_id)
        client.post(f"{path}/review")
        undrafted = get_application(engine, application_id)
        shown = client.get(f"{path}/draft").json()["draft_error"]
        client.post(f"{path}/draft")
        check_answers(client, application_id)
        ask_for_fills(client)
        unfilled = get_application(engine, application_id)
        _fill(client, application_id)

    assert (unreviewed.state, unreviewed.form_fields) == ("filled", [NAME, WHY])
    assert unreviewed.review_error is not None and unreviewed.unread_fields == PAGE_2
    assert undrafted.state == "form_captured" and shown == undrafted.draft_error is not None
    assert (unfilled.state, unfilled.fill_error) == ("answers_checked", "fill_agent_timeout")
    last = get_application(engine, application_id)
    assert [a.form_fields for a in (undrafted, unfilled, last)] == [[*STEP_1, *PAGE_2]] * 3
    assert _reviewed(engine, application_id) == ("reviewed", [])
    with Session(engine) as session:
        drafted = select(DraftAnswer.field_index).order_by(DraftAnswer.id)
        assert list(session.scalars(drafted)) == [1, 3]


@pytest.mark.parametrize("fails", [False, True], ids=["filled", "failed"])
def test_a_fill_again_while_the_form_is_reviewed_joins_one_page_with_both_fills_fields(
    tmp_path: Path, engine: Engine, application_id: int, monkeypatch: Any, fails: bool
):
    second = _down("form_filler") if fails else _filled(TEAM, LICENCE)
    results = [NO_PROBLEM, second, *([] if fails else [NO_PROBLEM]), *_drafted()]
    backend = _models(engine, _filled(LEVEL, TEAM), *results)
    errors: list[str | None] = []

    def again(*args: Any) -> Any:  # the first Review's run ended, its page has not joined yet
        monkeypatch.setattr("applai.form.review.agent.suggested", suggested)
        _fill(client, application_id, fill_again)  # once filled, reviewed too
        errors.append(get_application(engine, application_id).fill_error)
        return suggested(*args)

    monkeypatch.setattr("applai.form.review.agent.suggested", again)
    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)

    application = get_application(engine, application_id)
    assert errors == ["fill_agent_timeout" if fails else None]
    assert (application.fill_error, application.fill_again_at) == (None, None)
    assert application.form_fields == [*STEP_1, LEVEL, TEAM]
    assert application.unread_fields == ([] if fails else [LICENCE])
    assert states(engine, application_id) == ["filled", *SENT_BACK]
    assert [s.name for s in backend.specs].count("drafting") == 1


@pytest.mark.parametrize("left", LEFT.values(), ids=LEFT)
def test_a_fill_again_once_review_ended_keeps_no_field_of_the_fill_before(
    tmp_path: Path, engine: Engine, application_id: int, left: Any
):
    refills = [_down("form_filler"), _filled(TEAM), NO_PROBLEM, *_drafted(2)]
    backend = _models(engine, _filled(LEVEL), _down("review"), *refills)

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        if left:  # as that Review left a reviewed form
            move(session, application, "reviewed", "review")
            application.review_error, application.review_problems = None, left[1]
            session.execute(update(AgentRun).filter_by(agent="review").values(outcome=left[0]))
    with fill_client(tmp_path, backend) as client:  # applAI starts again
        for _ in range(2):
            _fill(client, application_id, fill_again)

    app = get_application(engine, application_id)
    assert app.form_fields == [*STEP_1, TEAM]
    assert (app.state, app.unread_fields, app.review_error) == ("drafted", [], None)


@pytest.mark.parametrize("stale", [_filled(LEVEL), _down("form_filler")], ids=["filled", "failed"])
def test_a_fill_begun_before_the_page_joined_is_not_kept_as_the_fill_with_it(
    tmp_path: Path, engine: Engine, application_id: int, stale: AgentResult | Exception
):
    opening = opens_its_tab(engine)

    def during(settings: Path) -> None:
        opening(settings)
        if len(backend.hooks) == 2:  # the page joins, its gate is passed: the plan is the same
            client.post(f"/api/applications/{application_id}/review")
            check_answers(client, application_id)

    results = [_filled(LEVEL), _down("review"), NO_PROBLEM, stale, LEVEL_FILLED, NO_PROBLEM]
    backend = Chrome(*results, during=during)

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
        _fill(client, application_id, fill_again)
        waiting = get_application(engine, application_id)
        ask_for_fills(client)

    assert (waiting.state, waiting.fill_error) == ("answers_checked", None)
    assert _reviewed(engine, application_id) == ("reviewed", [])
    assert get_application(engine, application_id).form_fields == [*STEP_1, LEVEL]


@pytest.mark.parametrize("missing", [False, True], ids=["clean", "missing answer"])
def test_fast_apply_passes_the_pages_gate_only_with_every_answer(
    tmp_path: Path, engine: Engine, application_id: int, missing: bool
):
    with Session(engine) as session, session.begin():
        session.get_one(Application, application_id).fast_apply_at = datetime(2026, 12, 7, 9, 0)
        session.execute(update(DraftAnswer).values(judge_issues=[]))  # step 1's, judged clean
    backend = _models(engine, _filled(*PAGE_2), NO_PROBLEM, *_drafted(missing=missing))

    with fill_client(tmp_path, backend) as client:
        _fill(client, application_id)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    app = get_application(engine, application_id)
    stopped = ("drafted", "answer_missing") if missing else ("answers_checked", None)
    assert (app.state, app.fast_apply_stopped) == stopped
    assert (sends, app.send_authorized_at) == ([], None)
