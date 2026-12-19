"""A one-page form's experience and education fields, read flat (no section), are planned by
code on any ATS: experience from the CV source, education from workday.yaml's first school."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from sqlalchemy import Engine
from test_code_fill import (  # type: ignore[import-not-found]
    _client as _copilot,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import (
    _fills as _fill_actions,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import (
    _post,  # pyright: ignore[reportPrivateUsage]
    _start,  # pyright: ignore[reportPrivateUsage]
)
from test_filling_cv import _sources  # type: ignore[import-not-found]
from test_filling_workday import (  # type: ignore[import-not-found]
    _by_field,  # pyright: ignore[reportPrivateUsage]
    _planned,  # pyright: ignore[reportPrivateUsage]
    _sent,  # pyright: ignore[reportPrivateUsage]
    _shown,  # pyright: ignore[reportPrivateUsage]
)
from test_form_filler import (  # type: ignore[import-not-found]
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_filler_options import NO_PROBLEM, _validate  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_form_reader import Chrome, _application, _get  # type: ignore[import-not-found]
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import FakeBackend
from applai.form.review_form import UNFILLED
from applai.form.workday import workday_rows
from applai.texts.drafting import drafted_fields

REQUIRED = ("Formation : Niveau d'études", "Formation : Commentaire")
LEVELS = ["Bac+3", "Bac+5", "Bac+8"]
SCHOOL = """\
education:
  - school: École Exemple d'ingénieurs
    degree: Diplôme d'ingénieure
    field_of_study: Informatique
    from: 2016
    to: 2019
"""
RANKED = "    level: 7\n    comment: Mention bien\n"
BULLETS = (
    "Pipelines : refonte de 30 pipelines Airflow, 40 % de temps de traitement en moins.\n"
    "Mise en place de tests de qualité de données dbt sur 120 tables; incidents divisés par deux.\n"
    "Animation d'un atelier mensuel de revue de données avec les équipes métier."
)


def _flat(label: str, kind: str, options: list[str] | None = None) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": False, "options": options or [],
            "section": None}  # fmt: skip


def _form(levels: list[str], required: bool = False) -> list[dict[str, Any]]:
    """The one-page form; required: the level and the comment, which workday.yaml may lack."""
    fields = [
        _flat("Expérience : Métier / fonction", "text"), _flat("Expérience : Entreprise", "text"),
        _flat("Expérience : Ville", "text"), _flat("Expérience : Date de début", "text"),
        _flat("Expérience : Date de fin", "text"), _flat("Expérience : Missions", "textarea"),
        _flat("Formation : Etablissement", "text"), _flat("Formation : Ville", "text"),
        _flat("Formation : Date de début", "text"), _flat("Formation : Date de fin", "text"),
        _flat("Formation : Diplôme", "text"),
        _flat("Formation : Niveau d'études", "select", levels),
        _flat("Formation : Spécialité", "text"), _flat("Formation : Commentaire", "textarea"),
        _flat("CV", "file"),
    ]  # fmt: skip
    return [{**f, "required": required and f["label"] in REQUIRED} for f in fields]


FORM = _form(LEVELS)
EXPECTED = [
    (0, "Expérience : Métier / fonction", "Ingénieure data"),
    (1, "Expérience : Entreprise", "Transports Exemple"), (2, "Expérience : Ville", "Lyon"),
    (3, "Expérience : Date de début", "2021"), (4, "Expérience : Date de fin", "2026"),
    (5, "Expérience : Missions", BULLETS),
    (6, "Formation : Etablissement", "École Exemple d'ingénieurs"),
    (8, "Formation : Date de début", "2016"), (9, "Formation : Date de fin", "2019"),
    (10, "Formation : Diplôme", "Diplôme d'ingénieure"),
    (11, "Formation : Niveau d'études", ["Bac+5"]),
    (12, "Formation : Spécialité", "Informatique"), (13, "Formation : Commentaire", "Mention bien"),
]  # fmt: skip


def _write_school(tmp_path: Path, school: str) -> None:
    (tmp_path / "workday.yaml").write_text(school)


@pytest.fixture
def candidate(tmp_path: Path, scanned_engine: Engine) -> Engine:
    """The demo candidate with her French CV source and a workday.yaml, on any site."""
    write_profile_without_cv_sources(tmp_path)
    _sources(tmp_path, "fr")
    _write_school(tmp_path, SCHOOL + RANKED)
    return scanned_engine


def _reviewed(tmp_path: Path, engine: Engine, fields: list[dict[str, Any]], report: Any):
    """The form planned, filled with the report and reviewed: the application, its review, the
    form_filler's input and the form gate's answer."""
    application_id = _application(engine, state="answers_checked",
                                  form_url="https://jobs.lever.co/exemple/4f2a/apply",
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=fields)  # fmt: skip
    backend = Chrome(report, NO_PROBLEM, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        gate = _validate(client, application_id)
    return _get(engine, application_id), review, backend, gate


def test_code_plans_every_field_of_a_flat_experience_and_education_block_on_any_site(
    tmp_path: Path, candidate: Engine
):
    with _copilot(tmp_path, FakeBackend([])) as client:
        answer = _post(client, _start(client), FORM)

    assert _fill_actions(answer) == EXPECTED  # « Ville » of the school: no value, no city of hers
    assert drafted_fields(FORM) == ([], None)  # none is a question for Drafting


def test_the_plan_gives_the_level_select_its_level_7_option_and_never_a_lower_one(
    tmp_path: Path, candidate: Engine
):
    without = _form(["Bac+3", "Bac+8"])  # no level-7 option

    held, _, _, _ = _reviewed(tmp_path, candidate, FORM, _shown(15, **{"11": "Bac+5"}))
    missing, review, _, gate = _reviewed(
        tmp_path, candidate, without, _shown(15, **{"11": {"unfilled": "option_missing"}})
    )

    assert _planned(held)[11] == ("choose", ["Bac+5"])
    assert _by_field(held)[11]["value"] == "Bac+5"
    assert _planned(missing)[11] == ("choose", ["Bac+5"])  # asked as written: the form lacks it
    assert (_by_field(missing)[11]["value"], _by_field(missing)[11]["unfilled"]) == (
        None,
        "option_missing",
    )  # neither Bac+3 nor Bac+8
    assert gate.status_code == 409
    assert {
        "severity": "blocking",
        "field": "Formation : Niveau d'études",
        "message": UNFILLED,
    } in review["problems"]


def test_a_workday_yaml_without_level_or_comment_loads_and_leaves_both_to_the_candidate(
    tmp_path: Path, candidate: Engine
):
    _write_school(tmp_path, SCHOOL)
    assert workday_rows(tmp_path) is not None

    form = _form(LEVELS, required=True)

    application, review, backend, _ = _reviewed(tmp_path, candidate, form, _shown(15))

    planned = _planned(application)
    assert 11 not in planned and 13 not in planned and 12 in planned
    assert "choices" not in _sent(backend)  # no model picks the level
    problems = {p["field"] for p in review["problems"]}
    assert {"Formation : Niveau d'études", "Formation : Commentaire"} <= problems
    assert application.send_authorized_at is None


def test_a_block_field_the_form_does_not_hold_is_a_review_problem_and_nothing_is_sent(
    tmp_path: Path, candidate: Engine
):
    report = _shown(
        15, **{"10": {"unfilled": "option_missing"}, "11": {"unfilled": "option_missing"}}
    )

    application, review, _, gate = _reviewed(tmp_path, candidate, FORM, report)

    assert application.state == "reviewed"
    for label in ("Formation : Diplôme", "Formation : Niveau d'études"):
        assert {"severity": "blocking", "field": label, "message": UNFILLED} in review["problems"]
    assert gate.status_code == 409
    assert application.send_authorized_at is None


def test_a_workday_yaml_applai_cannot_read_is_a_500_on_any_site_and_the_form_is_not_captured(
    tmp_path: Path, candidate: Engine
):
    (tmp_path / "workday.yaml").write_text("education: [school")

    with _copilot(tmp_path, FakeBackend([])) as client:
        aid = _start(client)
        refused = _post(client, aid, FORM)
        (tmp_path / "workday.yaml").write_text(SCHOOL)
        retried = _post(client, aid, FORM)

    assert refused.status_code == 500 and "workday.yaml" in refused.text
    assert retried.status_code == 200 and len(retried.json()["actions"]) == 11
    stored = _get(candidate, aid).form_fields or []
    assert [f["label"] for f in stored] == [f["label"] for f in FORM]  # captured by the retry


def test_a_failing_cv_source_or_workday_yaml_fails_the_plan_visibly_and_a_retry_plans_it_once(
    tmp_path: Path, candidate: Engine
):
    application_id = _application(candidate, state="answers_checked",
                                  form_url="https://jobs.lever.co/exemple/4f2a/apply",
                                  form_fields=FORM)  # fmt: skip
    source, rows = tmp_path / "cv" / "cv_fr.yaml", tmp_path / "workday.yaml"
    kept, good = source.read_bytes(), rows.read_text()
    source.write_text("name: Jeanne\n")  # a CV source that is no CV
    with _client(tmp_path, Chrome()) as client:
        _plan(client, application_id)
        no_source = _get(candidate, application_id)
        source.write_bytes(kept)
        rows.write_text("education: [school")  # never closed: applAI cannot read it
        _plan(client, application_id)
        no_rows = _get(candidate, application_id)
        rows.write_text(good)
        _plan(client, application_id)  # the retry

    for failed, name in ((no_source, "cv_fr.yaml"), (no_rows, "workday.yaml")):
        assert (failed.state, failed.fill_plan, failed.fill_fields) == (
            "answers_checked",
            None,
            None,
        )
        assert name in (failed.fill_error or "")  # the owner sees which file
    retried = _get(candidate, application_id)
    planned = _planned(retried)
    assert planned[11] == ("choose", ["Bac+5"]) and planned[0] == ("fill", "Ingénieure data")
    assert retried.fill_error is None
