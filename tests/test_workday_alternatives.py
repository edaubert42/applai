"""Each Workday tenant words its options its own way (#1128): code matches the candidate's rows of
workday.yaml to the options read, tries a row's alternatives in order, and picks a language level
by its rank; a row no option offers is asked as written, never replaced by a near one. Planned in
the real app on a real database; the models are mocked."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from test_filling_workday import (  # type: ignore[import-not-found]
    FIELDS,
    LABELS,
    MY_INFORMATION,
    _sent,  # pyright: ignore[reportPrivateUsage]
    _shown,  # pyright: ignore[reportPrivateUsage]
)
from test_form_filler import _client, _fills, _plan, opens_its_tab  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_form_filler_options import NO_PROBLEM  # type: ignore[import-not-found]
from test_form_reader import Chrome, _application, _get  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.form.workday import workday_rows

pytestmark = pytest.mark.usefixtures("profile_with_cv")

WORKDAY = "https://exemple-pharma.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/R-0042/apply"
SCHOOL, DEGREE, STUDY = FIELDS[7:10]  # School or University, Degree (options), Field of Study
SCHOOL_ROWS = """\
education:
  - school: Institut Exemple de Gestion
    degree: [Master of Science, Masters]
    field_of_study: [Informatique et sciences de l'information, Computer Science]
"""


def _planned_on(tmp_path: Path, engine: Engine, rows: str, fields: list[dict[str, Any]]) -> Any:
    """A Workday step read in Chrome, planned with rows as workday.yaml, then filled by the
    form_filler: each action of the stored plan by field, and the models."""
    (tmp_path / "workday.yaml").write_text(rows, encoding="utf-8")
    application_id = _application(engine, state="answers_checked", form_url=WORKDAY,
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=fields)  # fmt: skip
    backend = Chrome(_shown(len(fields)), NO_PROBLEM, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
    plan: list[dict[str, Any]] = _get(engine, application_id).fill_plan or []
    return {a["field"]: {k: v for k, v in a.items() if k not in ("field", "label")} for a in plan}, backend


def test_a_degree_takes_its_first_label_the_options_hold_and_a_search_list_gets_the_others(
    tmp_path: Path, engine: Engine
):
    degree = {**DEGREE, "options": ["Bachelors", "Masters", "Doctorate"]}  # this tenant's words

    planned, backend = _planned_on(tmp_path, engine, SCHOOL_ROWS, [SCHOOL, degree, STUDY])

    assert planned == {
        0: {"kind": "choose", "value": ["Institut Exemple de Gestion"]},
        1: {"kind": "choose", "value": ["Masters"]},  # decided by code: the label found alone
        2: {"kind": "choose", "value": ["Informatique et sciences de l'information"],
            "alternatives": [["Computer Science"]]},  # no options read: the extension searches
    }  # fmt: skip
    assert all("alternatives" not in a for a in _sent(backend)["actions"])  # the agent's as before


LEVEL_FIELDS = [
    {"label": "Language", "type": "select", "required": True, "options": ["English", "French"],
     "section": "Languages"},
    {"label": "Speaking", "type": "select", "required": False, "options": [],
     "section": "Languages"},
]  # fmt: skip


@pytest.mark.parametrize(
    ("options", "picked"),
    [
        (["1-Débutant", "2-Élémentaire", "3-Intermédiaire", "4-Avancé", "5-Courant"], "5-Courant"),
        (["Basique", "Intermédiaire", "Native"], "Native"),
        (["Débutant", "Intermédiaire", "Avancé"], "5/5"),  # none names rank 5: missing
        (["Native", "Native or bilingual"], "5/5"),  # several: missing, never one of them
    ],
)
def test_a_language_level_gets_the_one_option_naming_its_rank(
    tmp_path: Path, engine: Engine, options: list[str], picked: str
):
    rows = "languages:\n  - {language: French, levels: {speaking: 5}}\n"
    fields = [LEVEL_FIELDS[0], {**LEVEL_FIELDS[1], "options": options}]

    planned, _ = _planned_on(tmp_path, engine, rows, fields)

    assert planned == {
        0: {"kind": "choose", "value": ["French"]},
        1: {"kind": "choose", "value": [picked]},
    }


@pytest.mark.parametrize("cellular", ["Home Cellular", "Travail - Téléphone portable"])
def test_a_cellular_or_portable_option_is_chosen_as_the_mobile_device_type(
    tmp_path: Path, engine: Engine, cellular: str
):
    device = {**MY_INFORMATION[1], "options": ["Home Landline", cellular, "Fax"]}

    planned, _ = _planned_on(tmp_path, engine, LABELS, [device])

    assert planned == {0: {"kind": "choose", "value": [cellular]}}


def test_a_workday_yaml_written_with_single_strings_still_loads_unchanged(tmp_path: Path):
    (tmp_path / "workday.yaml").write_text(LABELS, encoding="utf-8")

    rows = workday_rows(tmp_path)

    assert rows is not None
    [master, _] = rows.education
    assert (master.degree, master.field_of_study) == ("Master's Degree", "Finance")
    assert [(lang.language, lang.overall) for lang in rows.languages] == [
        ("French", "Native"),
        ("English", "Advanced"),
    ]
    assert rows.skills == ("Python", "SQL", "Data Analysis")
    assert rows.my_information.how_did_you_hear == "Social Media"
