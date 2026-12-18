"""On a Workday form, Filling takes the candidate's schools, languages, skills and first-step
choices from workday.yaml, as Workday writes them: code plans each, the form_filler picks that
row or reports it missing, and Review flags a row left out."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine
from test_form_filler import (  # type: ignore[import-not-found]
    CV_NAME,
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_filler_options import (  # type: ignore[import-not-found]
    NO_PROBLEM,
    USAGE,
    _validate,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import Chrome, _application, _get  # type: ignore[import-not-found]
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult
from applai.form.review_form import UNFILLED
from applai.form.workday import workday_rows

pytestmark = pytest.mark.usefixtures("profile_with_cv")

# A fictional Workday tenant's « My Experience » step, as the form_reader reads it: one block
# of each section, and a skills list outside them.
FIELDS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "workday_my_experience.json").read_text()
)
WORKDAY = ("https://exemple-pharma.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/"
           "Data-Engineer_R-0042/apply/applyManually")  # fmt: skip
LEVER = "https://jobs.lever.co/exemple-pharma/4f2a/apply"
LABELS = """\
education:
  - school: Institut Exemple de Gestion
    degree: Master's Degree
    field_of_study: Finance
    from: 2020
    to: 2022
  - school: Université Exemple
    degree: Bachelor's Degree
    field_of_study: Mathematics
    from: 2017
    to: 2020
languages:
  - {language: French, fluent: true, overall: Native}
  - {language: English, fluent: false, overall: Advanced}
skills: [Python, SQL, Data Analysis]
my_information:
  how_did_you_hear: Social Media
  phone_device_type: Mobile Phone
  phone_country_code: France (+33)
"""
# The plan, on the fields to fill: schools at 7 and 13, languages at 19 and 23, skills at 27.
EXPECTED: dict[int, tuple[str, Any]] = {
    7: ("choose", ["Institut Exemple de Gestion"]), 8: ("choose", ["Master's Degree"]),
    9: ("choose", ["Finance"]), 11: ("fill", "2020"), 12: ("fill", "2022"),
    13: ("choose", ["Université Exemple"]), 14: ("choose", ["Bachelor's Degree"]),
    15: ("choose", ["Mathematics"]), 17: ("fill", "2017"), 18: ("fill", "2020"),
    19: ("choose", ["French"]), 20: ("choose", ["I am fluent in this language."]),
    22: ("choose", ["Native"]), 23: ("choose", ["English"]), 26: ("choose", ["Advanced"]),
    27: ("choose", ["Python", "SQL", "Data Analysis"]), 28: ("attach", "cv"),
}  # fmt: skip
EMPTY_FIRST_JOB = {"Job Title", "Company", "From"}  # required, left to the candidate here


def _shown(count: int, **shown: Any) -> AgentResult:
    """The form_filler's report on count fields to fill, the page showing values by number."""
    fields: list[dict[str, Any]] = []
    for i in range(count):
        value = shown.get(str(i))
        fields.append({"field": i, "value": None, "file": None, "unfilled": None,
                       **(value if isinstance(value, dict) else {"value": value})})  # fmt: skip
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=USAGE)


AS_PLANNED = {str(i): {"file": [CV_NAME]} if kind == "attach" else value[0] if
              kind == "choose" and len(value) == 1 else value
              for i, (kind, value) in EXPECTED.items()}  # fmt: skip


def _filled_in(tmp_path: Path, engine: Engine, report: AgentResult, url: str = WORKDAY):
    """The fixture's step of a Workday form, planned, filled with the report and reviewed: the
    stored application, the review, the models, and the form gate's answer."""
    application_id = _application(engine, state="answers_checked", form_url=url,
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=FIELDS)  # fmt: skip
    backend = Chrome(report, NO_PROBLEM, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        gate = _validate(client, application_id)
    return _get(engine, application_id), review, backend, gate


def _planned(application: Any) -> dict[int, tuple[str, Any]]:
    plan: list[dict[str, Any]] = application.fill_plan or []
    return {a["field"]: (a["kind"], a["value"]) for a in plan}


def _sent(backend: Chrome) -> dict[str, Any]:
    [spec] = [spec for spec in backend.specs if spec.name == "form_filler"]
    return json.loads(spec.input)


def _by_field(application: Any) -> dict[int, dict[str, Any]]:
    filled: list[dict[str, Any]] = application.filled_fields or []
    return {f["field"]: f for f in filled}


def test_the_schools_languages_and_skills_of_workday_yaml_are_picked_as_written(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "workday.yaml").write_text(LABELS)

    application, review, backend, _ = _filled_in(tmp_path, engine, _shown(29, **AS_PLANNED))

    assert application.state == "reviewed"
    assert _planned(application) == EXPECTED
    assert [f["label"] for f in application.fill_fields or []][13:19] == [f["label"] for f in
                                                                         FIELDS[7:13]]  # fmt: skip
    sent = _sent(backend)
    assert "choices" not in sent  # the form_filler picks none of them itself
    assert [a["value"] for a in sent["actions"] if a["field"] == 27] == [
        ["Python", "SQL", "Data Analysis"]
    ]
    assert "never a row that looks near" in backend.specs[0].system_prompt
    assert _by_field(application)[27]["value"] == ["Python", "SQL", "Data Analysis"]
    assert all(_by_field(application)[i]["unfilled"] is None for i in EXPECTED)
    assert {p["field"] for p in review["problems"]} == EMPTY_FIRST_JOB


def test_a_row_the_list_lacks_is_left_out_and_flagged_never_replaced_by_a_near_one(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "workday.yaml").write_text(LABELS)
    report = _shown(29, **{**AS_PLANNED, "9": {"unfilled": "option_missing"},
                           "15": "Applied Mathematics",  # a near row, picked against the rule
                           "27": ["Python", "SQL", "Accounting"]})  # fmt: skip

    application, review, _, gate = _filled_in(tmp_path, engine, report)

    filled = _by_field(application)
    assert [(filled[i]["value"], filled[i]["unfilled"]) for i in (9, 15, 27)] == [
        (None, "option_missing"),
        (None, "option_missing"),
        (["Python", "SQL"], "option_missing"),
    ]
    assert _planned(application) == EXPECTED  # a fill again asks for the same rows
    assert application.state == "reviewed"
    for label in ("Field of Study", "Type to Add Skills"):
        assert {"severity": "blocking", "field": label, "message": UNFILLED} in review["problems"]
    assert gate.status_code == 409
    assert _get(engine, application.id).send_authorized_at is None


@pytest.mark.parametrize(("labels", "url"), [(None, WORKDAY), (LABELS, LEVER)])
def test_without_workday_yaml_or_off_workday_the_form_is_planned_as_before(
    tmp_path: Path, engine: Engine, labels: str | None, url: str
):
    if labels is not None:
        (tmp_path / "workday.yaml").write_text(labels)

    application, _, backend, _ = _filled_in(tmp_path, engine, _shown(19), url)

    assert _planned(application) == {18: ("attach", "cv")}
    assert application.fill_fields == FIELDS
    assert _sent(backend)["choices"] == [17]  # the skills list, the form_filler's pick


MY_INFORMATION: list[dict[str, Any]] = [
    {"label": "Country Phone Code", "type": "select", "required": True,
     "options": ["Belgium (+32)", "France (+33)"], "section": None},
    {"label": "Phone Device Type", "type": "select", "required": True,
     "options": ["Landline", "Mobile Phone"], "section": None},
    {"label": "Phone Number", "type": "text", "required": True, "options": [], "section": None},
    {"label": "How Did You Hear About Us?", "type": "select", "required": True,
     "options": ["Job Board", "Social Media"], "section": None},
    {"label": "Do you have skills in SAP?", "type": "radio", "required": False,
     "options": ["Yes", "No"], "section": None},  # a question, not the skills list
]  # fmt: skip


def test_the_first_step_s_choices_of_workday_yaml_are_planned_by_code(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "workday.yaml").write_text(LABELS)
    application_id = _application(engine, state="answers_checked", form_url=WORKDAY,
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=MY_INFORMATION)  # fmt: skip
    report = _shown(5)
    report.output["choices"] = {"4": {"options": None, "rests_on": None}}
    backend = Chrome(report, NO_PROBLEM, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    assert _planned(_get(engine, application_id)) == {
        0: ("choose", ["France (+33)"]), 1: ("choose", ["Mobile Phone"]),
        2: ("fill", "6 00 00 00 00"), 3: ("choose", ["Social Media"]),
    }  # fmt: skip
    assert _sent(backend)["choices"] == [4]  # the question stays the form_filler's


CERTIFICATIONS: list[dict[str, Any]] = [
    {
        "label": "Certification",
        "type": "text",
        "required": False,
        "options": [],
        "section": "Certifications",
    },
    {
        "label": "Issued Date",
        "type": "month",
        "required": False,
        "options": [],
        "section": "Certifications",
    },
    {
        "label": "Expiration Date",
        "type": "month",
        "required": False,
        "options": [],
        "section": "Certifications",
    },
]
CERTIFICATION = "certifications:\n  - {name: Example Cert, issued: '03/2026', expires: '02/2029'}\n"


def test_workday_rows_hold_the_certifications_of_workday_yaml(tmp_path: Path):
    (tmp_path / "workday.yaml").write_text(CERTIFICATION)

    rows = workday_rows(tmp_path)

    assert rows is not None
    assert [(c.name, c.issued, c.expires) for c in rows.certifications] == [
        ("Example Cert", "03/2026", "02/2029")
    ]


def test_the_certifications_of_workday_yaml_are_planned_in_the_certifications_section(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "workday.yaml").write_text(CERTIFICATION)
    application_id = _application(
        engine,
        state="answers_checked",
        form_url=WORKDAY,
        read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
        form_fields=CERTIFICATIONS,
    )
    with _client(tmp_path, Chrome(_shown(3), NO_PROBLEM, during=opens_its_tab(engine))) as client:
        _plan(client, application_id)
        _fills(client)

    assert _planned(_get(engine, application_id)) == {
        0: ("fill", "Example Cert"),
        1: ("fill", "03/2026"),
        2: ("fill", "02/2029"),
    }


@pytest.mark.parametrize(
    ("options", "picked"),
    [
        (["Mobile", "Home", "Work"], "Mobile"),  # the site's name for it
        (["Mobile Phone", "Landline"], "Mobile Phone"),  # the stored label
        (["Home", "Work"], "Mobile Phone"),  # none names a mobile: the form_filler reports it
    ],
)
def test_the_mobile_device_type_is_the_option_naming_a_mobile_phone_whatever_the_site_calls_it(
    tmp_path: Path, engine: Engine, options: list[str], picked: str
):
    (tmp_path / "workday.yaml").write_text(LABELS)
    device = {**MY_INFORMATION[1], "options": options}
    application_id = _application(
        engine,
        state="answers_checked",
        form_url=WORKDAY,
        read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
        form_fields=[device],
    )
    backend = Chrome(_shown(1), NO_PROBLEM, during=opens_its_tab(engine))
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    assert _planned(_get(engine, application_id)) == {0: ("choose", [picked])}


@pytest.mark.parametrize(
    "malformed",
    [
        "education:\n  - school: Institut Exemple de Gestion\n    grade: Tres bien\n",
        "skills: [Python, SQL\n",  # never closed
        "languages:\n  - language: French\n    fluent: Institut Exemple\n",
        "certifications:\n  - {name: Example Cert, issued: '2026-03'}\n",  # not MM/YYYY
    ],
)
def test_a_malformed_workday_yaml_stops_the_fill_before_any_field_naming_the_file(
    tmp_path: Path, engine: Engine, malformed: str
):
    (tmp_path / "workday.yaml").write_text(malformed)
    application_id = _application(engine, state="answers_checked", form_url=WORKDAY,
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=FIELDS)  # fmt: skip
    backend = Chrome(_shown(29, **AS_PLANNED), NO_PROBLEM, during=opens_its_tab(engine))
    review = f"/api/applications/{application_id}/review"
    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        error = client.get(review).json()["fill_error"]
        stopped = _get(engine, application_id)
        (tmp_path / "workday.yaml").write_text(LABELS)  # fixed, « Réessayer » plans it again
        _plan(client, application_id)
        _fills(client)

    assert "workday.yaml" in error
    assert not any(word in error for word in ("Institut", "grade", "Tres", "SQL"))
    assert (stopped.state, stopped.fill_plan, stopped.fill_fields) == (
        "answers_checked", None, None
    )  # fmt: skip
    retried = _get(engine, application_id)
    assert (retried.state, retried.fill_error, _planned(retried)) == ("reviewed", None, EXPECTED)
    assert [spec.name for spec in backend.specs] == ["form_filler", "review"]  # one fill, after
