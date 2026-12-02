"""Filling plans the fields of add-another sections (experience, education) from the CV source:
each block cites its entry, code checks each value and writes descriptions, and fill adds the
blocks the plan has beyond those captured (applications.fill_fields)."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from demo_profile import profile_without_cv_sources
from playwright.sync_api import Browser
from sqlalchemy import Engine
from test_filling import (  # type: ignore[import-not-found]
    ANSWER,
    CV_BYTES,
    EXTENSION,
    EXTENSION_ID,
    PNG,
    QUESTION,
    _application,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _planned,  # pyright: ignore[reportPrivateUsage]
)
from test_filling_cv import _edit, _sources  # type: ignore[import-not-found]

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.cv import run_in_chromium
from applai.database import open_database
from applai.demo_fill import FILL_JS
from applai.drafting import drafted_fields
from applai.filling import FILLING_MODEL, FillingError, by_code_only, plan_fill
from applai.profile import load_profile

WORK, SCHOOL = "Expérience professionnelle", "Formation"


def _in(section: str, field: dict[str, Any]) -> dict[str, Any]:
    return {**field, "section": section}


JOB = [_in(WORK, _field("Intitulé du poste", "text")), _in(WORK, _field("Entreprise", "text")),
       _in(WORK, _field("Ville", "text")), _in(WORK, _field("De", "month")),
       _in(WORK, _field("À", "month")), _in(WORK, _field("Poste actuel", "checkbox")),
       _in(WORK, _field("Description", "textarea"))]  # fmt: skip
STUDY = [_in(SCHOOL, _field("École", "text")), _in(SCHOOL, _field("Diplôme", "text")),
         _in(SCHOOL, _field("Niveau", "select", ["Licence", "Master"]))]  # fmt: skip
FIELDS = [_field("Prénom", "text"), *JOB, *STUDY, QUESTION]  # the question is field 11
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
    _sources(tmp_path, "fr")

    def current_and_second_degree(source: dict[str, Any]) -> None:
        source["experience"][0]["dates"] = "2021 - aujourd'hui"
        source["education"].append({"school": "Université Exemple, Grenoble",
                                    "degree": "Licence de mathématiques",
                                    "dates": "2013 - 2016"})  # fmt: skip

    _edit(tmp_path, "fr", current_and_second_degree)
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _sections(jobs: list[dict[str, Any]], studies: list[dict[str, Any]]) -> AgentResult:
    usage = Usage(model=FILLING_MODEL, duration_ms=3000, input_tokens=2000, output_tokens=50)
    return AgentResult(output={"choices": {}, "sections": {"0": jobs, "1": studies}}, usage=usage)


def _with(block: dict[str, Any], **values: Any) -> dict[str, Any]:
    return {"entry": block["entry"], "values": {**block["values"], **values}}


def _plan(data_dir: Path, engine: Engine, *results: AgentResult | Exception) -> tuple[int, Any]:
    application_id = _application(engine, FIELDS)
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
    without_sources = _application(engine, FIELDS)
    no_run = FakeBackend([])
    plan_fill(AgentRunner(no_run), engine, data_dir, without_sources, load_profile(data_dir))

    assert drafted_fields(FIELDS) == ([11], None)  # no open question at the answers gate
    assert by_code_only(JOB) is False  # a page of them waits for the filling agent
    [spec] = backend.specs
    shown = ("Intitulé du poste", "Poste actuel", "Niveau", "Stagiaire data",
             "experience[1].roles[1]", "education[1]", "Licence de mathématiques")  # fmt: skip
    assert all(text in spec.input for text in shown)
    assert ANSWER not in spec.input and BULLETS.splitlines()[0] not in spec.input
    planned = _planned(engine, application_id)
    assert planned == EXPECTED and 5 not in planned  # « À » of the current job: no value
    assert no_run.specs == []  # without cv_sources the section fields stay empty
    assert _planned(engine, without_sources) == {0: ("fill", "Jeanne"), 11: ("fill", ANSWER)}


def test_a_text_missing_from_the_cited_entry_and_a_month_whose_year_it_lacks_are_dropped(
    data_dir: Path, engine: Engine
):
    jobs = [JOBS[0], _with(JOBS[1], **{"0": "Directrice data", "1": "Transports Exemple",
                                       "3": "03/2018"}), JOBS[2]]  # fmt: skip

    application_id, _ = _plan(data_dir, engine, _sections(jobs, STUDIES))

    planned = _planned(engine, application_id)
    assert not {8, 9, 11} & planned.keys()  # invented, another entry's, a year not in its dates
    assert (planned[10], planned[12]) == (("fill", "Villeurbanne"), ("fill", "12/2021"))


def test_a_description_is_its_entry_s_bullets_one_per_line_written_by_code(
    data_dir: Path, engine: Engine
):
    jobs = [JOBS[0], JOBS[1], _with(JOBS[2], **{"6": None})]

    application_id, backend = _plan(data_dir, engine, _sections(jobs, STUDIES))

    planned = _planned(engine, application_id)
    assert (planned[7], planned[14]) == (("fill", BULLETS), ("fill", ANALYST))
    assert 21 not in planned
    values = backend.specs[0].json_schema["properties"]["sections"]["properties"]["0"]
    assert values["items"]["properties"]["values"]["properties"]["6"] == {"enum": [True, None]}


def test_a_current_job_box_is_ticked_only_for_an_entry_ending_today(data_dir: Path, engine: Engine):
    jobs = [JOBS[0], _with(JOBS[1], **{"5": True}), JOBS[2]]  # 2020 - 2021: not a current job

    application_id, backend = _plan(data_dir, engine, _sections(jobs, STUDIES))

    planned = _planned(engine, application_id)
    assert planned[6] == ("choose", ["Poste actuel"]) and 13 not in planned
    values = backend.specs[0].json_schema["properties"]["sections"]["properties"]["0"]
    assert values["items"]["properties"]["values"]["properties"]["5"] == {"enum": [True, None]}


def _value(kind: str, planned: Any) -> Any:
    """A planned value as the extension reports it filled: an option chosen, or the text."""
    return planned[0] if kind == "choose" else planned


def _report(plan: dict[int, tuple[str, Any]], size: int) -> list[dict[str, Any]]:
    """Each field as the extension reports it, filled as planned."""
    return [{"field": i, "value": _value(*plan[i]) if i in plan else ""} for i in range(size)]


def test_planned_blocks_are_inserted_in_their_section_and_served_reported_and_reviewed(
    data_dir: Path, engine: Engine
):
    application_id, _ = _plan(data_dir, engine, _sections(JOBS, STUDIES))
    expanded = [FIELDS[0], *JOB * 3, *STUDY * 2, QUESTION]

    with _client(data_dir) as client:
        [fill] = client.get("/api/browser/fills", headers=EXTENSION).json()
        sent = client.post(f"/api/browser/fills/{application_id}", headers=EXTENSION,
                           json={"fields": _report(EXPECTED, len(expanded)),
                                 "screenshot": PNG})  # fmt: skip
        review = client.get(f"/api/applications/{application_id}/review").json()

    application = _get(engine, application_id)
    assert application.form_fields == FIELDS  # the answers keep their index there
    assert application.fill_fields == expanded
    assert fill["labels"] == [field["label"] for field in expanded]
    assert fill["sections"] == [field.get("section") for field in expanded]
    assert {a["field"]: (a["kind"], a["value"]) for a in fill["actions"]} == EXPECTED
    assert sent.status_code == 204 and application.state == "filled"
    reviewed = {f["field"]: (f["label"], f["value"]) for f in review["fields"]}
    assert len(reviewed) == len(expanded)
    assert reviewed[25] == ("École", "Université Exemple")
    assert reviewed[28] == (QUESTION["label"], ANSWER)


# A fictional form: one experience block and one education block, each section's « Ajouter un
# autre » drawing a copy of its last block, its fields emptied and renamed.
FORM_HTML = """<form action="/apply" method="post">
  <label>Prénom <input name="first"></label>
  <div role="group" aria-labelledby="work"><h3 id="work">Expérience professionnelle</h3>
    <div class="block"><label>Intitulé du poste <input name="title"></label>
      <label>Entreprise <input name="company"></label><label>Ville <input name="city"></label>
      <div data-automation-id="dateInputWrapper"><label>De
        <input name="from" data-automation-id="dateSectionMonth-input"></label>
        <input name="from-year" data-automation-id="dateSectionYear-input"></div>
      <div data-automation-id="dateInputWrapper"><label>À
        <input name="to" data-automation-id="dateSectionMonth-input"></label>
        <input name="to-year" data-automation-id="dateSectionYear-input"></div>
      <label><input type="checkbox" name="current"> Poste actuel</label>
      <label>Description <textarea name="description"></textarea></label></div>
    <button type="button" class="add">Ajouter un autre</button></div>
  <div role="group" aria-labelledby="school"><h3 id="school">Formation</h3>
    <div class="block"><label>École <input name="school"></label>
      <label>Diplôme <input name="degree"></label>
      <label>Niveau <select name="level"><option value="">-</option>
        <option value="l">Licence</option><option value="m">Master</option></select></label></div>
    <button type="button" class="add">Ajouter un autre</button></div>
  <label>Pourquoi Pivoine Analytics ? <textarea name="why"></textarea></label>
</form>
<script>
  let added = 0;
  for (const add of document.querySelectorAll("button.add")) add.addEventListener("click", () => {
    const block = add.previousElementSibling.cloneNode(true);
    added += 1;
    for (const c of block.querySelectorAll("input, textarea, select")) {
      Object.assign(c, { name: `${c.name}-${added}`, value: "", checked: false });
    }
    add.before(block);
  });
</script>"""


def test_a_form_with_one_block_per_section_gets_every_cv_entry_added_and_filled(
    data_dir: Path, engine: Engine
):
    application_id, _ = _plan(data_dir, engine, _sections(JOBS, STUDIES))
    script = FILL_JS.read_text(encoding="utf-8").replace("export ", "")

    with _client(data_dir) as client:
        [fill] = client.get("/api/browser/fills", headers=EXTENSION).json()

        def _run(browser: Browser) -> tuple[Any, int]:
            page = browser.new_page()
            try:
                page.set_content(FORM_HTML)
                page.add_script_tag(content=script)
                res = page.evaluate(
                    "(fill) => fillForm(fill.actions, {}, document, fill.labels, fill.sections)",
                    fill,
                )
                return res, page.locator(".block").count()
            finally:
                page.close()

        filled, blocks = run_in_chromium(_run)
        sent = client.post(f"/api/browser/fills/{application_id}", headers=EXTENSION,
                           json={"fields": filled, "screenshot": PNG})  # fmt: skip

    assert blocks == 5  # 3 experiences, 2 degrees: 3 blocks added
    assert sent.status_code == 204
    assert all("unfilled" not in field for field in filled)
    values = {f["field"]: f["value"] for f in _get(engine, application_id).filled_fields or []}
    assert {i: values[i] for i in EXPECTED} == {i: _value(*p) for i, p in EXPECTED.items()}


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
    application_id = _application(engine, FIELDS, fill_plan=[], fill_fields=FIELDS)  # an old plan
    profile = load_profile(data_dir)

    with pytest.raises((AgentError, FillingError)):
        plan_fill(AgentRunner(FakeBackend([result])), engine, data_dir, application_id, profile)
    failed = _get(engine, application_id)
    with _client(data_dir) as client:
        served = client.get("/api/browser/fills", headers=EXTENSION).json()
    plan_fill(AgentRunner(FakeBackend([_sections(JOBS, STUDIES)])), engine, data_dir,
              application_id, profile)  # fmt: skip

    assert (failed.fill_plan, failed.fill_fields, failed.state) == (None, None, "answers_checked")
    assert error in (failed.fill_error or "")  # the owner sees it on the application
    assert served == []  # nothing is served, so nothing is filled
    assert _planned(engine, application_id) == EXPECTED  # the retry plans each block once
    assert _get(engine, application_id).fill_error is None


def test_a_page_asking_how_the_candidate_heard_waits_for_drafting_where_the_source_is_known():
    page: list[dict[str, Any]] = [{"label": "How did you hear about us?", "type": "text"}]

    assert by_code_only(page) is False
