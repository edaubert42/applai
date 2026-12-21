"""Review (« Relecture »): fresh-context Sonnet checks filled forms; code flags empty required."""

import json
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import LAST, filled_in_chrome
from helpers import ScriptedBackend
from review_forms import (
    ANSWER,
    CLEAN_FILLED,
    CV_FILE,
    FIELDS,
    LETTER,
    LETTER_FILE,
    NOON,
    OFFER_TITLE,
    client_of,
    form_application,
    form_client,
    ok_reply,
    sent_form,
    with_cv_sources,
)
from review_forms import data_dir as data_dir  # fixture
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind
from applai.form.review.agent import REVIEW_MODEL, SYSTEM_PROMPT
from applai.form.review_form import ReviewError, review_form
from applai.models import AgentRun, Application, Label, StateChange
from applai.profile import load_profile

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
PLAN = [{"field": 0, "label": "Nom complet", "kind": "fill", "value": "Jeanne Dupont"}]


def test_empty_required_field_is_blocking_in_code_and_merges_agent_problems(
    engine: Engine, data_dir: Path
):
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": None},
              {"field": 2, "value": "Court"}]  # fmt: skip
    app_id = form_application(engine, filled=filled)
    warn = {"severity": "warning", "field": "Pourquoi Pivoine Analytics ?", "message": "Incomplet."}
    backend, profile = ScriptedBackend([ok_reply([warn])]), load_profile(data_dir)
    problems = review_form(AgentRunner(backend), engine, data_dir, app_id, profile, lambda: NOON)
    assert [(p.severity, p.field) for p in problems] == [
        ("blocking", "CV"), ("warning", "Pourquoi Pivoine Analytics ?"),
    ]  # fmt: skip
    assert problems[0].message == "required_empty"
    fact_ids = {f["id"] for f in json.loads(backend.specs[0].input)["profile"]["facts"]}
    for fact in profile.facts:
        if fact.status != "validated" or fact.diffusion == "never":
            assert fact.id not in fact_ids
    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        assert app.state == "reviewed" and app.review_agent_run_id is not None
        assert app.review_problems is not None and len(app.review_problems) == 2
        run = session.get_one(AgentRun, app.review_agent_run_id)
        assert (run.agent, run.model, run.application_id, run.outcome) == (
            "review", REVIEW_MODEL, app_id, "ok",
        )  # fmt: skip
        moved = session.scalars(select(StateChange).where(StateChange.application_id == app_id))
        row = moved.one()
        assert (row.from_state, row.to_state, row.actor) == ("filled", "reviewed", "review")


def test_clean_filled_form_moves_to_reviewed_with_no_problems(engine: Engine, data_dir: Path):
    app_id = form_application(engine, filled=CLEAN_FILLED)
    runner = AgentRunner(ScriptedBackend([ok_reply([])]))
    assert review_form(runner, engine, data_dir, app_id, load_profile(data_dir), lambda: NOON) == []
    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        assert (app.state, app.review_problems, app.review_error) == ("reviewed", [], None)


def test_fill_post_triggers_review_and_exposes_review_and_screenshot_routes(
    engine: Engine, data_dir: Path
):
    app_id = form_application(engine, state="answers_checked", fill_plan=PLAN)
    with form_client(data_dir) as client:
        assert client.get(f"/api/applications/{app_id}/screenshot").status_code == 404
        filled_in_chrome(engine, data_dir, app_id, CLEAN_FILLED, ok_reply([]))
        body = client.get(f"/api/applications/{app_id}/review").json()
        assert (body["state"], body["problems"], body["has_screenshot"]) == ("reviewed", [], True)
        assert (body["fields"][0]["value"], body["fields"][1]["file"]) == (
            "Jeanne Dupont", ["cv-jeanne.pdf"],
        )  # fmt: skip
        shot = client.get(f"/api/applications/{app_id}/screenshot")
        assert shot.status_code == 200 and shot.headers["content-type"] == "image/jpeg"
        assert shot.content == LAST  # the last screenshot the agent took


def test_agent_error_records_review_error_stays_filled_and_retry_route_recovers(
    engine: Engine, data_dir: Path
):
    app_id = form_application(engine, state="answers_checked", fill_plan=PLAN)
    with form_client(data_dir, ok_reply([])) as client:  # the retry's review
        filled_in_chrome(engine, data_dir, app_id, CLEAN_FILLED,
                         AgentError("review", FailureKind.TIMEOUT))  # fmt: skip
        first = client.get(f"/api/applications/{app_id}/review").json()
        assert first["state"] == "filled" and first["problems"] is None
        assert first["review_error"] and "timeout" in first["review_error"]
        assert not first["review_error"].startswith("Review failed")  # the page says it
        assert client.post(f"/api/applications/{app_id}/review").status_code == 202
        after = client.get(f"/api/applications/{app_id}/review").json()
        assert (after["state"], after["review_error"], after["problems"]) == ("reviewed", None, [])
        assert client.post(f"/api/applications/{app_id}/review").status_code == 409
        assert client.post("/api/applications/99999/review").status_code == 404
        assert client.get("/api/applications/99999/review").status_code == 404


class _RefilledMeanwhile(ScriptedBackend):
    """The form is filled again (applai.api.browser) while Review reads the old fields."""

    def __init__(self, engine: Engine, application_id: int, outcome: AgentResult | Exception):
        super().__init__([outcome])
        self.engine, self.application_id = engine, application_id

    def run(self, spec: AgentSpec) -> AgentResult:
        with Session(self.engine) as session, session.begin():
            app = session.get_one(Application, self.application_id)
            app.filled_fields, app.review_problems = CLEAN_FILLED, None
        return super().run(spec)


@pytest.mark.parametrize("outcome", [ok_reply([]), AgentError("review", FailureKind.TIMEOUT)])
def test_a_review_of_a_form_filled_again_meanwhile_writes_nothing(
    engine: Engine, data_dir: Path, outcome: AgentResult | Exception
):
    old = [{"field": 0, "value": "Jeanne"}, {"field": 1, "file": None}]
    app_id = form_application(engine, state="reviewed", filled=old)
    backend = _RefilledMeanwhile(engine, app_id, outcome)

    with pytest.raises((ReviewError, AgentError)):  # stale, or the model's own error
        review_form(
            AgentRunner(backend), engine, data_dir, app_id, load_profile(data_dir), lambda: NOON
        )

    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        # The refill's own review writes its problems or its error, not this one.
        assert (app.state, app.review_problems, app.review_error) == ("reviewed", None, None)


def _refilled(engine: Engine) -> int:
    """A form filled again whose review failed: reviewed, no problems, an error."""
    return form_application(engine, state="reviewed", filled=CLEAN_FILLED, review_error="timeout")


def _review_of(engine: Engine, app_id: int) -> tuple[str, Any, Any]:
    with Session(engine) as session:
        app = session.get_one(Application, app_id)
        return app.state, app.review_problems, app.review_error


def _no_moves(engine: Engine) -> bool:
    with Session(engine) as session:
        return not session.scalars(select(StateChange)).all()


def test_a_review_failed_after_a_refill_runs_again_on_its_filled_fields(
    engine: Engine, data_dir: Path
):
    app_id = _refilled(engine)
    warn = {"severity": "warning", "field": "Site web", "message": "Vide."}
    backend = ScriptedBackend([ok_reply([warn])])
    with client_of(data_dir, backend) as client:
        assert client.post(f"/api/applications/{app_id}/review").status_code == 202
    assert "Jeanne Dupont" in backend.specs[0].input  # its filled fields are the ones reviewed
    assert _review_of(engine, app_id) == ("reviewed", [warn], None)
    assert _no_moves(engine)  # reviewed stays reviewed


def test_a_review_asked_again_is_refused_unless_it_failed_after_a_refill(
    engine: Engine, data_dir: Path
):
    done = form_application(engine, state="reviewed", filled=CLEAN_FILLED, review_problems=[])
    stale_error = form_application(engine, state="reviewed", filled=CLEAN_FILLED,
                               review_problems=[], review_error="timeout")  # fmt: skip
    running = form_application(engine, state="reviewed", filled=CLEAN_FILLED)
    backend = ScriptedBackend([])
    with client_of(data_dir, backend) as client:
        answers = [client.post(f"/api/applications/{i}/review").status_code
                   for i in (done, stale_error, running)]  # fmt: skip
    assert answers == [409, 409, 409]
    assert backend.specs == []  # no model call
    assert _review_of(engine, running) == ("reviewed", None, None)


def test_a_review_failing_again_after_a_refill_records_it_and_a_second_ask_is_safe(
    engine: Engine, data_dir: Path
):
    app_id = _refilled(engine)
    backend = ScriptedBackend([AgentError("review", FailureKind.TIMEOUT), ok_reply([])])
    with client_of(data_dir, backend) as client:
        assert client.post(f"/api/applications/{app_id}/review").status_code == 202
        shown = client.get(f"/api/applications/{app_id}/review").json()
        assert client.get("/api/browser/locks", headers=EXTENSION).json() == []
        assert client.get("/api/browser/sends", headers=EXTENSION).json() == []
        assert (shown["state"], shown["problems"]) == ("reviewed", None)
        assert shown["review_error"] and "timeout" in shown["review_error"]
        assert client.post(f"/api/applications/{app_id}/review").status_code == 202
    assert _review_of(engine, app_id) == ("reviewed", [], None)
    assert len(backend.specs) == 2
    assert _no_moves(engine)


NOT_TAILORED = {"severity": "blocking", "field": "CV", "message": "cv_title_not_tailored"}


def _reviewed(
    engine: Engine, data_dir: Path, app_id: int, *problems: dict[str, str]
) -> tuple[list[tuple[str, str, str]], dict[str, Any]]:
    """Review the application, the model finding problems: what is kept, and its input."""
    backend = ScriptedBackend([ok_reply(list(problems))])
    found = review_form(
        AgentRunner(backend), engine, data_dir, app_id, load_profile(data_dir), lambda: NOON
    )
    return [(p.severity, p.field, p.message) for p in found], json.loads(backend.specs[0].input)


def _form_checked(data_dir: Path, app_id: int, note: str | None = None) -> int:
    with form_client(data_dir) as client:
        body = {} if note is None else {"note": note}
        return client.post(f"/api/applications/{app_id}/form-checked", json=body).status_code


def test_an_untailored_cv_attached_is_blocking_in_code_and_the_form_gate_refuses_it(
    engine: Engine, data_dir: Path
):
    with_cv_sources(data_dir)
    app_id = sent_form(engine)

    problems, sent = _reviewed(engine, data_dir, app_id)

    assert problems == [("blocking", "CV", "cv_title_not_tailored")]
    source_line = "Stagiaire ingénieure data, pipelines de données fiables"
    assert sent["attachments"]["cv"] == {"title_line": source_line, "tailored": False,
                                         "file": CV_FILE}  # fmt: skip
    assert _form_checked(data_dir, app_id) == 409
    assert _review_of(engine, app_id)[0] == "reviewed"
    assert _form_checked(data_dir, app_id, "La ligne de titre de la source convient.") == 409
    assert _review_of(engine, app_id)[0] == "reviewed"


def test_a_tailored_cv_and_the_offers_letter_get_no_code_problem(engine: Engine, data_dir: Path):
    with_cv_sources(data_dir)
    app_id = sent_form(engine, headline="Portfolio Analytics & AI")

    assert _reviewed(engine, data_dir, app_id)[0] == []  # CI/CD in the answer is no marker


def test_the_agents_input_holds_the_cv_title_line_and_the_letter_attached(
    engine: Engine, data_dir: Path
):
    with_cv_sources(data_dir)
    app_id = sent_form(engine, headline="Portfolio Analytics & AI")

    sent = _reviewed(engine, data_dir, app_id)[1]

    assert sent["attachments"] == {
        "cv": {"title_line": "Portfolio Analytics & AI · Stage 6 mois", "tailored": True,
               "file": CV_FILE},
        "cover_letter": {"company": "Pivoine Analytics",
                         "subject": "Objet : Stage - Portfolio Analytics & AI Intern",
                         "text": LETTER, "file": LETTER_FILE},
    }  # fmt: skip


def test_the_subject_review_expects_names_a_workday_offers_reference_in_its_url(
    engine: Engine, data_dir: Path
):
    url = "https://brightwave.wd3.myworkdayjobs.com/en-US/careers/job/Paris/Intern_REQ-20012345"
    app_id = sent_form(engine, url=url)

    letter = _reviewed(engine, data_dir, app_id)[1]["attachments"]["cover_letter"]

    assert letter["subject"].endswith(" (réf. REQ-20012345)")


def test_a_workday_internship_marked_full_time_gets_the_internship_title_line_and_intro(
    engine: Engine, data_dir: Path
):
    with_cv_sources(data_dir)
    app_id = sent_form(engine, headline="Portfolio Analytics & AI", title="Data engineer",
                   description="Vous recherchez un stage de 6 mois.",
                   contract="FULL_TIME")  # fmt: skip

    cv = _reviewed(engine, data_dir, app_id)[1]["attachments"]["cv"]

    assert cv["title_line"] == "Portfolio Analytics & AI · Stage 6 mois"


def test_a_gender_marker_in_a_text_sent_is_blocking_and_names_its_field(
    engine: Engine, data_dir: Path
):
    letter = LETTER.replace("Votre stage en analyse de portefeuille", "Le poste Data Engineer H/F")
    answer = "Ingénieur(e) data, j'ai construit la prévision des délais de 120 entrepôts."
    app_id = sent_form(engine, letter=letter, answer=answer, site="f/h")

    problems, _ = _reviewed(engine, data_dir, app_id)

    assert sorted(problems) == [
        ("blocking", "Lettre de motivation", "gender_marker"),
        ("blocking", "Pourquoi Pivoine Analytics ?", "gender_marker"),
        ("blocking", "Site web", "gender_marker"),
    ]  # fmt: skip
    assert _form_checked(data_dir, app_id, "C'est le titre de l'offre.") == 409
    assert _review_of(engine, app_id)[0] == "reviewed"


def test_a_fixed_cv_has_no_title_line_and_no_cv_title_not_tailored(engine: Engine, data_dir: Path):
    app_id = sent_form(engine)  # the profile has no cv_sources

    problems, sent = _reviewed(engine, data_dir, app_id)

    assert problems == []
    assert sent["attachments"]["cv"] == {"title_line": None, "tailored": False, "file": CV_FILE}


def test_a_models_blocking_problem_refuses_the_form_gate_unless_a_note_says_why(
    engine: Engine, data_dir: Path
):
    with_cv_sources(data_dir)
    letter = LETTER.replace("Votre stage en analyse de portefeuille", "Votre CDI")
    app_id = sent_form(engine, headline="Portfolio Analytics & AI", letter=letter)
    wrong = {"severity": "blocking", "field": "Lettre de motivation",
             "message": "La lettre vise un CDI, l'offre est un stage."}  # fmt: skip

    assert _reviewed(engine, data_dir, app_id, wrong)[0] == [
        ("blocking", "Lettre de motivation", wrong["message"])
    ]
    assert _form_checked(data_dir, app_id) == 409
    assert _form_checked(data_dir, app_id, "   ") == 409
    assert _review_of(engine, app_id)[0] == "reviewed"
    note = "La lettre parle du stage ; le CDI est celui proposé après."
    assert _form_checked(data_dir, app_id, note) == 204
    with Session(engine) as session:
        assert session.get_one(Application, app_id).state == "form_checked"
        notes = session.scalars(select(Label.note).where(Label.application_id == app_id))
        assert notes.all() == [note]


def test_an_empty_required_field_refuses_the_form_gate_even_with_a_note(
    engine: Engine, data_dir: Path
):
    app_id = form_application(engine, filled=[{"field": 0, "value": "Jeanne Dupont"}])
    assert ("blocking", "CV", "required_empty") in _reviewed(engine, data_dir, app_id)[0]

    assert _form_checked(data_dir, app_id, "Le CV est joint, je l'ai vérifié.") == 409

    assert _review_of(engine, app_id)[0] == "reviewed"
    with Session(engine) as session:
        assert session.scalars(select(Label)).all() == []


def test_no_cv_attached_gives_no_cv_title_not_tailored(engine: Engine, data_dir: Path):
    with_cv_sources(data_dir)
    pseudo: dict[str, Any] = {"label": "Pseudo", "type": "text", "required": False, "options": []}
    no_file: list[dict[str, Any]] = [FIELDS[0], pseudo, FIELDS[2], FIELDS[3]]
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "value": "jdupont"},
              {"field": 2, "value": ANSWER}, {"field": 3, "value": ""}]  # fmt: skip
    app_id = form_application(engine, filled=filled, title=OFFER_TITLE, fields=no_file)

    problems, sent = _reviewed(engine, data_dir, app_id)

    assert (problems, sent["attachments"]) == ([], {})


def test_the_system_prompt_states_the_consistency_rule_and_the_three_checks():
    for words in (
        "contradicts the offer", "company", "job title", "contract", "length", "start date",
        "place", "language", "title line", "generic", "translated", "masculine",
        "CV_<First>_<Last>.pdf", "Lettre_de_motivation_<First>_<Last>.pdf",
        "Cover_letter_<First>_<Last>.pdf",
    ):  # fmt: skip
        assert words in SYSTEM_PROMPT


def test_only_warnings_let_the_form_gate_move_as_before(engine: Engine, data_dir: Path):
    app_id = sent_form(engine)
    warn = {"severity": "warning", "field": "Site web", "message": "Vide."}
    assert _reviewed(engine, data_dir, app_id, warn)[0] == [("warning", "Site web", "Vide.")]

    assert _form_checked(data_dir, app_id) == 204

    assert _review_of(engine, app_id)[0] == "form_checked"


def test_a_failed_review_call_records_its_error_and_a_second_review_writes_once(
    engine: Engine, data_dir: Path
):
    with_cv_sources(data_dir)
    app_id = sent_form(engine)
    backend = ScriptedBackend([AgentError("review", FailureKind.TIMEOUT), ok_reply([])])

    with pytest.raises(AgentError):
        review_form(
            AgentRunner(backend), engine, data_dir, app_id, load_profile(data_dir), lambda: NOON
        )

    state, problems, error = _review_of(engine, app_id)
    assert (state, problems) == ("filled", None) and error and "timeout" in error
    with client_of(data_dir, backend) as client:
        assert client.post(f"/api/applications/{app_id}/review").status_code == 202
        assert client.post(f"/api/applications/{app_id}/review").status_code == 409
    assert _review_of(engine, app_id) == ("reviewed", [NOT_TAILORED], None)
    assert len(backend.specs) == 2


def test_a_cv_source_review_cannot_read_records_its_error_and_asks_no_model(
    engine: Engine, data_dir: Path
):
    with_cv_sources(data_dir)
    app_id = sent_form(engine)
    source = data_dir / "cv" / "cv_fr.yaml"
    source.rename(data_dir / "cv_fr.yaml")
    backend = ScriptedBackend([ok_reply([])])

    with client_of(data_dir, backend) as client:
        assert client.post(f"/api/applications/{app_id}/review").status_code == 202
        state, problems, error = _review_of(engine, app_id)
        assert (state, problems, backend.specs) == ("filled", None, []) and error
        (data_dir / "cv_fr.yaml").rename(source)
        assert client.post(f"/api/applications/{app_id}/review").status_code == 202

    assert _review_of(engine, app_id) == ("reviewed", [NOT_TAILORED], None)
    assert len(backend.specs) == 1
