"""Filling plans the fields of add-another sections (experience, education) from the CV source:
each block cites its entry, and code checks each value and writes descriptions."""

from pathlib import Path
from typing import Any

import pytest
from chrome_reading import Chrome
from demo_cv import demo_cv_sources
from demo_profile import profile_without_cv_sources
from helpers import EXTENSION_ID, edit_cv_source
from pivoine_filling import (
    ANSWER,
    CV_BYTES,
    EXTENSION,
    QUESTION,
    answered_application,
    filling_client,
    form_field,
    stored_application,
    stored_plan,
)
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.form.filling import FillingError, plan_fill
from applai.form.sections import FILLING_MODEL
from applai.models import Application
from applai.profile import load_profile
from applai.texts.draft.fields import drafted_fields

WORK, SCHOOL = "Expérience professionnelle", "Formation"


def _in(section: str, field: dict[str, Any]) -> dict[str, Any]:
    return {**field, "section": section}


JOB = [_in(WORK, form_field("Intitulé du poste", "text")),
       _in(WORK, form_field("Entreprise", "text")),
       _in(WORK, form_field("Ville", "text")), _in(WORK, form_field("De", "month")),
       _in(WORK, form_field("À", "month")), _in(WORK, form_field("Poste actuel", "checkbox")),
       _in(WORK, form_field("Description", "textarea"))]  # fmt: skip
STUDY = [_in(SCHOOL, form_field("École", "text")), _in(SCHOOL, form_field("Diplôme", "text")),
         _in(SCHOOL, form_field("Niveau", "select", ["Licence", "Master"]))]  # fmt: skip
FIELDS = [form_field("Prénom", "text"), *JOB, *STUDY, QUESTION]  # the question is field 11
JOBS = [
    {"entry": "experience[0]", "values": {"0": "Ingénieure data", "1": "Transports Exemple",
     "2": "Lyon", "3": "09/2021", "4": None, "5": True, "6": True}},
    {"entry": "experience[1].roles[0]", "values": {"0": "Data analyst", "1": "Énergie Exemple",
     "2": "Villeurbanne", "3": "01/2020", "4": "12/2021", "5": None, "6": True}},
    {"entry": "experience[1].roles[1]", "values": {"0": "Stagiaire data", "1": "Énergie Exemple",
     "2": "Villeurbanne", "3": "06/2019", "4": "12/2020", "5": None, "6": True}},
]  # fmt: skip
STUDIES = [
    {"entry": "education[0]", "values": {"0": "École Exemple d'ingénieurs",
     "1": "Diplôme d'ingénieure", "2": ["Master"]}},
    {"entry": "education[1]", "values": {"0": "Université Exemple",
     "1": "Licence de mathématiques", "2": ["Licence"]}},
]  # fmt: skip
BULLETS = (
    "Pipelines : refonte de 30 pipelines Airflow, 40 % de temps de traitement en moins.\n"
    "Mise en place de tests de qualité de données dbt sur 120 tables; incidents divisés par deux.\n"
    "Animation d'un atelier mensuel de revue de données avec les équipes métier."
)
ANALYST = "Tableaux de bord Grafana de suivi de la consommation pour 15 000 clients."
INTERN = "Premier modèle de prévision de consommation en Python, repris par l'équipe."
# The plan on applications.fill_fields: 3 experience blocks at 1, 8, 15, 2 schools at 22, 25.
EXPECTED = {
    0: ("fill", "Jeanne"), 1: ("fill", "Ingénieure data"), 2: ("fill", "Transports Exemple"),
    3: ("fill", "Lyon"), 4: ("fill", "09/2021"), 6: ("choose", ["Poste actuel"]),
    7: ("fill", BULLETS), 8: ("fill", "Data analyst"), 9: ("fill", "Énergie Exemple"),
    10: ("fill", "Villeurbanne"), 11: ("fill", "01/2020"), 12: ("fill", "12/2021"),
    14: ("fill", ANALYST), 15: ("fill", "Stagiaire data"), 16: ("fill", "Énergie Exemple"),
    17: ("fill", "Villeurbanne"), 18: ("fill", "06/2019"), 19: ("fill", "12/2020"),
    21: ("fill", INTERN), 22: ("fill", "École Exemple d'ingénieurs"),
    23: ("fill", "Diplôme d'ingénieure"), 24: ("choose", ["Master"]),
    25: ("fill", "Université Exemple"), 26: ("fill", "Licence de mathématiques"),
    27: ("choose", ["Licence"]), 28: ("fill", ANSWER),
}  # fmt: skip


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The demo profile with its French CV source: a current job, and a second degree."""
    profile = profile_without_cv_sources()
    (tmp_path / "profile.yaml").write_text(f"{profile}\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(CV_BYTES)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    demo_cv_sources(tmp_path, "fr")

    def current_and_second_degree(source: dict[str, Any]) -> None:
        source["experience"][0]["dates"] = "2021 - aujourd'hui"
        source["education"].append({"school": "Université Exemple, Grenoble",
                                    "degree": "Licence de mathématiques",
                                    "dates": "2013 - 2016"})  # fmt: skip

    edit_cv_source(tmp_path, current_and_second_degree)
    return tmp_path


def _sections(jobs: list[dict[str, Any]], studies: list[dict[str, Any]]) -> AgentResult:
    usage = Usage(model=FILLING_MODEL, duration_ms=3000, input_tokens=2000, output_tokens=50)
    return AgentResult(output={"sections": {"0": jobs, "1": studies}}, usage=usage)


def _with(block: dict[str, Any], **values: Any) -> dict[str, Any]:
    return {"entry": block["entry"], "values": {**block["values"], **values}}


def _plan(data_dir: Path, engine: Engine, *results: AgentResult | Exception) -> tuple[int, Any]:
    application_id = answered_application(engine, FIELDS)
    backend = FakeBackend(results)
    plan_fill(AgentRunner(backend), engine, data_dir, application_id, load_profile(data_dir))
    return application_id, backend


def test_section_fields_are_not_drafted_and_the_filling_agent_plans_them_from_the_cv_source(
    data_dir: Path, engine: Engine
):
    application_id, backend = _plan(data_dir, engine, _sections(JOBS, STUDIES))
    (data_dir / "profile.yaml").write_text(
        f"{profile_without_cv_sources()}\ncv: cv/jeanne-dupont.pdf\n"
    )
    without_sources = answered_application(engine, FIELDS)
    no_run = FakeBackend([])
    plan_fill(AgentRunner(no_run), engine, data_dir, without_sources, load_profile(data_dir))

    assert drafted_fields(FIELDS) == ([11], None)  # no open question at the answers gate
    [spec] = backend.specs
    shown = ("Intitulé du poste", "Poste actuel", "Niveau", "Stagiaire data",
             "experience[1].roles[1]", "education[1]", "Licence de mathématiques")  # fmt: skip
    assert all(text in spec.input for text in shown)
    assert ANSWER not in spec.input and BULLETS.splitlines()[0] not in spec.input
    planned = stored_plan(engine, application_id)
    assert planned == EXPECTED and 5 not in planned  # « À » of the current job: no value
    assert no_run.specs == []  # without cv_sources the section fields stay empty
    assert stored_plan(engine, without_sources) == {0: ("fill", "Jeanne"), 11: ("fill", ANSWER)}


def test_a_section_list_with_one_option_twice_is_planned_and_that_option_is_no_pick(
    data_dir: Path, engine: Engine
):
    level = _in(SCHOOL, form_field("Niveau", "select", ["Licence", "Master", "Licence"]))
    fields = [level if field["label"] == "Niveau" else field for field in FIELDS]
    profile = load_profile(data_dir)
    one_left = [STUDIES[0], _with(STUDIES[1], **{"2": None})]
    planned, refused = answered_application(engine, fields), answered_application(engine, fields)

    runner = AgentRunner(Chrome(_sections(JOBS, one_left)))
    plan_fill(runner, engine, data_dir, planned, profile)
    with pytest.raises(AgentError, match="schema_mismatch"):  # STUDIES picks « Licence »
        runner = AgentRunner(Chrome(_sections(JOBS, STUDIES)))
        plan_fill(runner, engine, data_dir, refused, profile)

    assert stored_plan(engine, planned) == {i: a for i, a in EXPECTED.items() if i != 27}
    assert stored_application(engine, refused).fill_plan is None


def test_a_workday_yaml_without_schools_leaves_the_schools_to_the_cv_plan(
    data_dir: Path, engine: Engine
):
    (data_dir / "workday.yaml").write_text("skills: [Python]\n")
    workday = ("https://exemple-pharma.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/"
               "Data-Engineer_R-0042/apply/applyManually")  # fmt: skip
    application_id = answered_application(engine, FIELDS)
    with Session(engine) as session, session.begin():
        session.execute(update(Application).values(form_url=workday))
    backend = FakeBackend([_sections(JOBS, STUDIES)])

    plan_fill(AgentRunner(backend), engine, data_dir, application_id, load_profile(data_dir))

    planned = stored_plan(engine, application_id)
    assert planned[22] == ("fill", "École Exemple d'ingénieurs")
    assert planned[25] == ("fill", "Université Exemple")


def test_a_text_missing_from_the_cited_entry_and_a_month_whose_year_it_lacks_are_dropped(
    data_dir: Path, engine: Engine
):
    jobs = [JOBS[0], _with(JOBS[1], **{"0": "Directrice data", "1": "Transports Exemple",
                                       "3": "03/2018"}), JOBS[2]]  # fmt: skip

    application_id, _ = _plan(data_dir, engine, _sections(jobs, STUDIES))

    planned = stored_plan(engine, application_id)
    assert not {8, 9, 11} & planned.keys()  # invented, another entry's, a year not in its dates
    assert (planned[10], planned[12]) == (("fill", "Villeurbanne"), ("fill", "12/2021"))


def test_a_description_is_its_entry_s_bullets_one_per_line_written_by_code(
    data_dir: Path, engine: Engine
):
    jobs = [JOBS[0], JOBS[1], _with(JOBS[2], **{"6": None})]

    application_id, backend = _plan(data_dir, engine, _sections(jobs, STUDIES))

    planned = stored_plan(engine, application_id)
    assert (planned[7], planned[14]) == (("fill", BULLETS), ("fill", ANALYST))
    assert 21 not in planned
    values = backend.specs[0].json_schema["properties"]["sections"]["properties"]["0"]
    assert values["items"]["properties"]["values"]["properties"]["6"] == {"enum": [True, None]}


def test_a_current_job_box_is_ticked_only_for_an_entry_ending_today(data_dir: Path, engine: Engine):
    jobs = [JOBS[0], _with(JOBS[1], **{"5": True}), JOBS[2]]  # 2020 - 2021: not a current job

    application_id, backend = _plan(data_dir, engine, _sections(jobs, STUDIES))

    planned = stored_plan(engine, application_id)
    assert planned[6] == ("choose", ["Poste actuel"]) and 13 not in planned
    values = backend.specs[0].json_schema["properties"]["sections"]["properties"]["0"]
    assert values["items"]["properties"]["values"]["properties"]["5"] == {"enum": [True, None]}


def _citing(entry: str) -> AgentResult:
    return _sections([JOBS[0], {**JOBS[1], "entry": entry}, JOBS[2]], STUDIES)


@pytest.mark.parametrize(("result", "error"), [
    (AgentError("filling", FailureKind.TIMEOUT), "agent filling failed: timeout"),
    (_citing(""), "section 0 cites no entry"), (_citing("experience[7]"), "section 0 cites no"),
    (_citing("education[0]"), "section 0 does not cite each experience"),
], ids=["failed-run", "no-entry", "a-missing-one", "another-kind"])  # fmt: skip
def test_a_failed_run_or_a_value_citing_no_entry_or_a_missing_one_fails_the_whole_plan(
    data_dir: Path, engine: Engine, result: AgentResult | Exception, error: str
):
    application_id = answered_application(
        engine, FIELDS, fill_plan=[], fill_fields=FIELDS
    )  # an old plan
    profile = load_profile(data_dir)

    with pytest.raises((AgentError, FillingError)):
        plan_fill(AgentRunner(FakeBackend([result])), engine, data_dir, application_id, profile)
    failed = stored_application(engine, application_id)
    with filling_client(data_dir) as client:
        served = client.get("/api/browser/locks", headers=EXTENSION).json()
    plan_fill(AgentRunner(FakeBackend([_sections(JOBS, STUDIES)])), engine, data_dir,
              application_id, profile)  # fmt: skip

    assert (failed.fill_plan, failed.fill_fields, failed.state) == (None, None, "answers_checked")
    assert error in (failed.fill_error or "")  # the owner sees it on the application
    assert served == []  # nothing is served, so nothing is filled
    assert stored_plan(engine, application_id) == EXPECTED  # the retry plans each block once
    assert stored_application(engine, application_id).fill_error is None


def test_a_first_block_without_its_end_month_still_gets_the_blocks_planned_after_it(
    data_dir: Path, engine: Engine
):
    current = [field for field in JOB if field["label"] != "À"]  # Workday hides it
    fields = [FIELDS[0], *current, *JOB, QUESTION]  # block 1 at 1-6, block 2 at 7-13
    application_id = answered_application(engine, fields)
    result = _sections(JOBS, [])
    del result.output["sections"]["1"]
    backend = FakeBackend([result])

    plan_fill(AgentRunner(backend), engine, data_dir, application_id, load_profile(data_dir))

    [spec] = backend.specs
    assert '"label": "À"' in spec.input  # the agent plans the largest block: its end month too
    application = stored_application(engine, application_id)
    labels = [field["label"] for field in application.fill_fields or []]
    assert labels == [f["label"] for f in [FIELDS[0], *current, *JOB, *JOB, QUESTION]]
    plan = {a["field"]: (a["label"], a["kind"], a["value"]) for a in application.fill_plan or []}
    assert all(labels[field] == label for field, (label, _, _) in plan.items())
    assert plan[1] == ("Intitulé du poste", "fill", "Ingénieure data")  # block 1, no « À »
    assert plan[5] == ("Poste actuel", "choose", ["Poste actuel"])
    assert plan[6] == ("Description", "fill", BULLETS)
    assert plan[10] == ("De", "fill", "01/2020")  # block 2's own fields
    assert plan[11] == ("À", "fill", "12/2021")
    assert plan[17] == ("De", "fill", "06/2019")  # the added block, after the last
    assert plan[18] == ("À", "fill", "12/2020")
    assert 12 not in plan and 4 in plan  # block 2 is not current; block 1's « De » is planned
