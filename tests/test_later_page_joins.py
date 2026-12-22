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
from later_pages import WHY_TEXT, check_answers, states, step_1_checked
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind
from applai.models import Application, DraftAnswer

pytestmark = pytest.mark.usefixtures("profile_with_cv")

type Field = dict[str, Any]
LEVEL: Field = {
    "label": "Niveau d'anglais",
    "type": "select",
    "required": True,
    "options": ["Débutant", "Courant"],
    "page": 2,
}
TEAM: Field = {
    "label": "Quelle équipe vous attire ?",
    "type": "textarea",
    "required": True,
    "options": [],
    "page": 2,
}
CONSENT: Field = {
    "label": "J'accepte la politique de confidentialité",
    "type": "checkbox",
    "required": True,
    "options": [],
    "page": 2,
}
CITY: Field = {"label": "Ville", "type": "text", "required": False, "options": [], "page": 2}
PAGE_2 = [LEVEL, TEAM, CONSENT, CITY]  # fields 2 to 5 once joined
LICENCE: Field = {**LEVEL, "label": "Permis B", "options": ["Oui", "Non"], "page": 3}
STEP_1 = [{**NAME, "page": 1}, {**WHY, "page": 1}]
TEAM_TEXT = "L'équipe data, pour ses prévisions."
FLUENT = {"options": ["Courant"], "rests_on": "base_answers"}
BLANK = {"options": None, "rests_on": None}
SENT_BACK = ["reviewed", "form_captured", "drafted"]


def _filled(
    *unread: Field, values: tuple[Any, ...] = (), choices: dict[str, Any] | None = None
) -> AgentResult:
    """The form_filler's run: step 1 filled, then the values of the fields after it, its picks
    when choice fields were sent, and the fields it met on pages it was sent none of."""
    shown = enumerate(["Jeanne Dupont", WHY_TEXT, *values])
    output: dict[str, Any] = {
        "fields": [{"field": i, "value": v, "file": None, "unfilled": None} for i, v in shown],
        "error": None,
        "unread_fields": list(unread),
    }
    if choices is not None:
        output["choices"] = choices
    return AgentResult(output=output, usage=USAGE)


def _all_filled() -> AgentResult:
    values = ("Courant", TEAM_TEXT, [CONSENT["label"]], "Lyon")
    return _filled(values=values, choices={"2": FLUENT})


def _drafted(index: int = 3, missing: bool = False) -> list[AgentResult]:
    """Drafting's run on the page's question, then the judge's; one no fact answers has none."""
    text = [{"text": TEAM_TEXT, "facts": ["F1"]}]
    answer = {"missing": "Les faits ne citent aucune équipe."} if missing else text
    drafted = AgentResult(output={"answers": {str(index): answer}}, usage=USAGE)
    judged = AgentResult(output={"verdicts": [{"supported": True, "reason": None}]}, usage=USAGE)
    return [drafted] if missing else [drafted, judged]


def _problems(application: Application) -> list[tuple[str, str]]:
    return [(p["field"], p["message"]) for p in application.review_problems or []]


def _names(backend: Chrome) -> list[str]:
    return [spec.name for spec in backend.specs]


class _Reviewing(Chrome):
    """The models, where meanwhile runs once, during the first Review's model call."""

    meanwhile: Callable[[], None] | None = None

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "review" and (meanwhile := self.meanwhile):
            self.meanwhile = None
            meanwhile()
        return super().run(spec)


def test_a_required_page_joins_is_answered_at_its_own_gate_and_the_whole_form_is_filled(
    tmp_path: Path, engine: Engine
):
    application_id = step_1_checked(engine)
    backend = Chrome(
        _filled(*PAGE_2, LICENCE),
        NO_PROBLEM,
        *_drafted(),
        _all_filled(),
        NO_PROBLEM,
        during=opens_its_tab(engine),
    )

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        joined = get_application(engine, application_id)
        checked = check_answers(client, application_id)
        ask_for_fills(client)

    assert joined.form_fields == [*STEP_1, *PAGE_2]
    assert (joined.state, joined.unread_fields) == ("drafted", [LICENCE])
    assert states(engine, application_id)[:4] == ["filled", *SENT_BACK]
    assert json.loads(backend.specs[2].input)["questions"][0]["field"] == 3
    assert checked == [(3, "question")]  # no answer of page 1
    sent = json.loads(backend.specs[4].input)
    assert {a["field"]: a["value"] for a in sent["actions"]} == {
        0: "Jeanne Dupont",
        1: WHY_TEXT,
        3: TEAM_TEXT,
        4: [CONSENT["label"]],
        5: "Lyon",
    }
    assert sent["choices"] == [2]
    application = get_application(engine, application_id)
    assert (application.state, application.review_problems) == ("reviewed", [])


def test_the_page_joined_does_not_tailor_the_cv_again(tmp_path: Path, engine: Engine):
    demo_cv_sources(tmp_path, "fr", "en")
    application_id = step_1_checked(engine)
    backend = Chrome(_filled(TEAM), NO_PROBLEM, *_drafted(2), during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        gate = client.get(f"/api/applications/{application_id}/draft").json()

    assert get_application(engine, application_id).state == "drafted"
    assert _names(backend) == ["form_filler", "review", "drafting", "drafting_judge"]
    assert (gate["cv_changes"], gate["cv_photo"]) == ([], None)


def test_a_third_page_joins_in_its_turn_and_a_gate_with_nothing_to_decide_is_passed(
    tmp_path: Path, engine: Engine
):
    application_id = step_1_checked(engine)
    licence = {"options": ["Oui"], "rests_on": "base_answers"}
    second = _filled(LICENCE, values=("Courant",), choices={"2": FLUENT})
    third = _filled(values=("Courant", "Oui"), choices={"2": FLUENT, "3": licence})
    backend = Chrome(
        _filled(LEVEL),
        NO_PROBLEM,
        second,
        NO_PROBLEM,
        third,
        NO_PROBLEM,
        during=opens_its_tab(engine),
    )

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        gates = [check_answers(client, application_id)]
        ask_for_fills(client)
        joined = get_application(engine, application_id)
        gates.append(check_answers(client, application_id))
        ask_for_fills(client)

    assert gates == [[], []]  # « Valider les réponses » alone, and no Drafting run
    assert _names(backend) == ["form_filler", "review"] * 3
    assert (joined.state, joined.form_fields) == ("drafted", [*STEP_1, LEVEL, LICENCE])
    application = get_application(engine, application_id)
    assert (application.state, application.review_problems) == ("reviewed", [])


@pytest.mark.parametrize("values", [(None,), ()], ids=["left empty", "not reported"])
def test_a_field_of_the_page_left_empty_blocks_and_the_page_is_not_sent_back(
    tmp_path: Path, engine: Engine, values: tuple[Any, ...]
):
    application_id = step_1_checked(engine)
    backend = Chrome(
        _filled(LEVEL),
        NO_PROBLEM,
        _filled(values=values, choices={"2": BLANK}),
        NO_PROBLEM,
        during=opens_its_tab(engine),
    )

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        check_answers(client, application_id)
        ask_for_fills(client)
        refused = client.post(f"/api/applications/{application_id}/form-checked", json={})

    application = get_application(engine, application_id)
    assert (application.state, refused.status_code) == ("reviewed", 409)
    assert _problems(application) == [(LEVEL["label"], "required_empty")]
    assert states(engine, application_id).count("form_captured") == 1


def test_an_optional_page_before_the_one_that_joins_stays_unread_with_its_warning(
    tmp_path: Path, engine: Engine
):
    application_id = step_1_checked(engine)
    licence = {"2": {"options": ["Oui"], "rests_on": "base_answers"}}
    again = _filled(CITY, values=("Oui",), choices=licence)  # page 2 met again on the way
    backend = Chrome(
        _filled(CITY, LICENCE), NO_PROBLEM, again, NO_PROBLEM, during=opens_its_tab(engine)
    )

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        joined = get_application(engine, application_id)
        check_answers(client, application_id)
        ask_for_fills(client)

    assert (joined.form_fields, joined.unread_fields) == ([*STEP_1, LICENCE], [CITY])
    application = get_application(engine, application_id)
    assert (application.state, application.unread_fields) == ("reviewed", [CITY])
    assert _problems(application) == [(CITY["label"], "unread_field:2")]


def test_neither_an_entry_in_error_nor_a_copilot_applications_page_joins(
    tmp_path: Path, engine: Engine
):
    entry = {**LEVEL, "error": "Champ obligatoire"}
    now = datetime.now(UTC).replace(tzinfo=None)
    copilot = add_application(
        engine,
        state="answers_checked",
        form_fields=[NAME, WHY],
        read_in_chrome_at=now,
        copilot_at=now,
        copilot_tab_id=TAB,
    )
    backend = Chrome(
        _filled(LEVEL), NO_PROBLEM, _filled(entry), NO_PROBLEM, during=opens_its_tab(engine)
    )

    with fill_client(tmp_path, backend) as client:
        plan(client, copilot)
        ask_for_fills(client)
        other = step_1_checked(engine)
        plan(client, other)
        ask_for_fills(client)

    kept = [get_application(engine, i) for i in (copilot, other)]
    assert [(a.state, a.form_fields, a.unread_fields) for a in kept] == [
        ("filled", [NAME, WHY], [LEVEL]),
        ("reviewed", [NAME, WHY], [entry]),
    ]
    assert [_problems(a) for a in kept] == [
        [(LEVEL["label"], "unread_field:2")],
        [(LEVEL["label"], "site_entry_error")],
    ]


def test_each_step_that_fails_is_shown_and_its_retry_joins_and_drafts_the_page_once(
    tmp_path: Path, engine: Engine
):
    application_id = step_1_checked(engine)
    backend = Chrome(
        _filled(*PAGE_2),
        AgentError("review", FailureKind.TIMEOUT),
        NO_PROBLEM,
        AgentError("drafting", FailureKind.TIMEOUT),
        *_drafted(),
        AgentError("form_filler", FailureKind.TIMEOUT),
        _all_filled(),
        NO_PROBLEM,
        during=opens_its_tab(engine),
    )
    path = f"/api/applications/{application_id}"
    seen: list[Application] = []

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        seen.append(get_application(engine, application_id))
        client.post(f"{path}/review")
        seen.append(get_application(engine, application_id))
        shown = client.get(f"{path}/draft").json()["draft_error"]
        client.post(f"{path}/draft")
        check_answers(client, application_id)
        ask_for_fills(client)
        seen.append(get_application(engine, application_id))
        plan(client, application_id)
        ask_for_fills(client)

    unreviewed, undrafted, unfilled = seen
    assert (unreviewed.state, unreviewed.form_fields) == ("filled", [NAME, WHY])
    assert unreviewed.review_error is not None and unreviewed.unread_fields == PAGE_2
    assert undrafted.state == "form_captured" and shown == undrafted.draft_error is not None
    assert (unfilled.state, unfilled.fill_error) == ("answers_checked", "fill_agent_timeout")
    assert [a.form_fields for a in (undrafted, unfilled)] == [[*STEP_1, *PAGE_2]] * 2
    application = get_application(engine, application_id)
    assert (application.state, application.form_fields) == ("reviewed", [*STEP_1, *PAGE_2])
    with Session(engine) as session:
        drafted = select(DraftAnswer.field_index).order_by(DraftAnswer.id)
        assert list(session.scalars(drafted)) == [1, 3]


def test_a_form_filled_again_while_it_is_reviewed_joins_one_page_with_both_fills_fields(
    tmp_path: Path, engine: Engine
):
    application_id = step_1_checked(engine)
    backend = _Reviewing(
        _filled(LEVEL, TEAM),
        _filled(TEAM, LICENCE),
        NO_PROBLEM,
        *_drafted(),
        NO_PROBLEM,
        during=opens_its_tab(engine),
    )

    with fill_client(tmp_path, backend) as client:

        def again() -> None:
            fill_again(client, application_id)
            ask_for_fills(client)  # filled and reviewed before the first Review ends

        backend.meanwhile = again
        plan(client, application_id)
        ask_for_fills(client)

    application = get_application(engine, application_id)
    assert application.form_fields == [*STEP_1, LEVEL, TEAM]
    assert (application.state, application.unread_fields) == ("drafted", [LICENCE])
    assert states(engine, application_id) == ["filled", *SENT_BACK]
    assert _names(backend).count("drafting") == 1


def test_a_fill_again_that_failed_while_the_form_is_reviewed_leaves_no_error_on_the_page(
    tmp_path: Path, engine: Engine
):
    application_id = step_1_checked(engine)
    backend = _Reviewing(
        _filled(LEVEL),
        AgentError("form_filler", FailureKind.TIMEOUT),
        NO_PROBLEM,
        during=opens_its_tab(engine),
    )
    failed: list[str | None] = []

    with fill_client(tmp_path, backend) as client:

        def again() -> None:
            fill_again(client, application_id)
            ask_for_fills(client)
            failed.append(get_application(engine, application_id).fill_error)

        backend.meanwhile = again
        plan(client, application_id)
        ask_for_fills(client)

    application = get_application(engine, application_id)
    assert failed == ["fill_agent_timeout"]
    assert (application.state, application.form_fields) == ("drafted", [*STEP_1, LEVEL])
    assert (application.fill_error, application.fill_again_at) == (None, None)


@pytest.mark.parametrize("stale", [_filled(LEVEL), AgentError("form_filler", FailureKind.TIMEOUT)])
def test_a_fill_begun_before_the_page_joined_is_not_kept_as_the_fill_with_it(
    tmp_path: Path, engine: Engine, stale: AgentResult | Exception
):
    application_id = step_1_checked(engine)
    opening = opens_its_tab(engine)

    def during(settings: Path) -> None:
        opening(settings)
        if len(backend.hooks) == 2:  # the page joins, its gate is passed: the plan is the same
            client.post(f"/api/applications/{application_id}/review")
            check_answers(client, application_id)

    last = _filled(values=("Courant",), choices={"2": FLUENT})
    backend = Chrome(
        _filled(LEVEL),
        AgentError("review", FailureKind.TIMEOUT),
        NO_PROBLEM,
        stale,
        last,
        NO_PROBLEM,
        during=during,
    )

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        fill_again(client, application_id)
        ask_for_fills(client)
        waiting = get_application(engine, application_id)
        ask_for_fills(client)

    assert (waiting.state, waiting.fill_error) == ("answers_checked", None)
    application = get_application(engine, application_id)
    assert (application.state, application.review_problems) == ("reviewed", [])
    assert application.form_fields == [*STEP_1, LEVEL]


@pytest.mark.parametrize("missing", [False, True], ids=["clean", "missing answer"])
def test_fast_apply_passes_the_pages_gate_only_with_every_answer(
    tmp_path: Path, engine: Engine, missing: bool
):
    application_id = step_1_checked(engine)
    with Session(engine) as session, session.begin():
        session.get_one(Application, application_id).fast_apply_at = datetime(2026, 12, 7, 9, 0)
        for answer in session.scalars(select(DraftAnswer)):
            answer.judge_issues = []  # step 1's answer, judged clean
    backend = Chrome(
        _filled(*PAGE_2), NO_PROBLEM, *_drafted(missing=missing), during=opens_its_tab(engine)
    )

    with fill_client(tmp_path, backend) as client:
        plan(client, application_id)
        ask_for_fills(client)
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    application = get_application(engine, application_id)
    assert (application.state, application.fast_apply_stopped) == (
        ("drafted", "answer_missing") if missing else ("answers_checked", None)
    )
    assert (sends, application.send_authorized_at) == ([], None)
