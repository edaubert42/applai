"""Review never suggests a CV title line « Corriger » refuses (#1133): its prompt lists the rules
headline_problem applies, and code checks the title the model suggests. Real SQLite, migrations
and app; the model is mocked.

Paths covered: a first review, a review again after « Corriger » kept a title line."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from helpers import ScriptedBackend
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_review_form import (  # type: ignore[import-not-found]
    NOON,
    _client,  # pyright: ignore[reportPrivateUsage]
    _ok,  # pyright: ignore[reportPrivateUsage]
    _sent,  # pyright: ignore[reportPrivateUsage]
    _with_cv_sources,  # pyright: ignore[reportPrivateUsage]
)
from test_review_form import data_dir as data_dir  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentRunner, AgentSpec
from applai.form.review_form import SYSTEM_PROMPT, review_form
from applai.models import Application
from applai.profile import load_profile
from applai.texts.cv_tailoring import headline_problem

OFFER = "Data/ML Analyst/Scientist"
KEPT = "Data & ML Analyst & Scientist"
WRONG = "Le titre du CV n'est pas celui de l'offre."
TWO_FORMS = "holds two forms (H/F, (e), / or a middle dot)"


def _cv_problem(suggested: str | None) -> dict[str, Any]:
    return {"severity": "blocking", "field": "CV", "message": WRONG, "suggested_title": suggested}


def _review(engine: Engine, data_dir: Path, app_id: int, *problems: dict[str, Any]) -> AgentSpec:
    """Review the application, the model finding problems: the spec the model got."""
    backend = ScriptedBackend([_ok(list(problems))])
    review_form(AgentRunner(backend), engine, data_dir, app_id, load_profile(data_dir), lambda: NOON)
    return backend.specs[0]


def _shown(data_dir: Path, app_id: int) -> list[dict[str, Any]]:
    """The CV's problems the review page shows."""
    with _client(data_dir) as client:
        body = client.get(f"/api/applications/{app_id}/review").json()
    return [problem for problem in body["problems"] if problem["field"] == "CV"]


def test_the_reviews_title_line_rule_lists_every_reason_headline_problem_refuses():
    refused = ["", "Data engineer Stage", "Data engineer Pivoine Analytics", "D" * 46, OFFER,
               "IA Engineer"]  # fmt: skip

    reasons = {headline_problem(headline, "Pivoine Analytics") for headline in refused}

    assert None not in reasons and len(reasons) == len(refused)
    assert all(str(reason) in SYSTEM_PROMPT for reason in reasons)


def test_a_suggested_title_headline_problem_refuses_is_dropped_and_the_message_says_why(
    engine: Engine, data_dir: Path
):
    _with_cv_sources(data_dir)
    app_id = _sent(engine, headline="Data Analyst", title=OFFER)

    spec = _review(engine, data_dir, app_id, _cv_problem(OFFER))

    assert spec.json_schema["properties"]["problems"]["items"]["properties"]["suggested_title"]
    shown = _shown(data_dir, app_id)
    assert shown == [{"severity": "blocking", "field": "CV",
                      "message": f"{WRONG} Titre suggéré écarté, « Corriger » le refuse : "
                                 f"{TWO_FORMS}."}]  # fmt: skip
    assert OFFER not in shown[0]["message"]
    with Session(engine) as session:
        assert session.get_one(Application, app_id).state == "reviewed"


def test_a_suggested_title_headline_problem_accepts_is_shown_in_the_message(
    engine: Engine, data_dir: Path
):
    _with_cv_sources(data_dir)
    app_id = _sent(engine, headline="Data Analyst", title=OFFER)

    _review(engine, data_dir, app_id, _cv_problem(KEPT), _cv_problem(None))

    assert [problem["message"] for problem in _shown(data_dir, app_id)] == [
        f"{WRONG} Titre suggéré : « {KEPT} ».", WRONG,
    ]  # fmt: skip


def test_a_title_line_kept_after_corriger_reaches_the_next_review_with_the_rule_it_passes(
    engine: Engine, data_dir: Path
):
    _with_cv_sources(data_dir)
    app_id = _sent(engine, headline="Data Analyst", title=OFFER)
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, app_id)
        application.copilot_at, application.copilot_tab_id = datetime(2026, 12, 20, 9), 7
    with _client(data_dir) as client:
        url = f"/api/applications/{app_id}/cv/headline"
        assert client.post(url, json={"text": KEPT}).status_code == 200

    spec = _review(engine, data_dir, app_id)

    title_line = json.loads(spec.input)["attachments"]["cv"]["title_line"]
    assert title_line.startswith(KEPT) and "/" not in title_line
    assert TWO_FORMS in SYSTEM_PROMPT and '"/" between two words becomes " & "' in SYSTEM_PROMPT
    assert spec.system_prompt == SYSTEM_PROMPT and _shown(data_dir, app_id) == []
