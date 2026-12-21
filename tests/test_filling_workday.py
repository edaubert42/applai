"""On a Workday form, Filling takes the candidate's schools, languages, skills and first-step
choices from workday.yaml, as Workday writes them: code plans each, the form_filler picks that
row or reports it missing, and Review flags a row left out."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import (
    CV_NAME,
    NO_PROBLEM,
    ask_for_fills,
    fill_client,
    opens_its_tab,
    plan_fill,
    validate_and_authorize,
)
from chrome_reading import Chrome, add_application, get_application
from chrome_reading import engine as engine  # fixture
from sqlalchemy import Engine
from workday_filling import (
    FIELDS,
    LABELS,
    MY_INFORMATION,
    filled_by_field,
    form_filler_input,
    planned_by_field,
    shown_report,
)

from applai.agents import AgentResult
from applai.form.review.problems import UNFILLED
from applai.form.workday import workday_rows

pytestmark = pytest.mark.usefixtures("profile_with_cv")

WORKDAY = ("https://exemple-pharma.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/"
           "Data-Engineer_R-0042/apply/applyManually")  # fmt: skip
LEVER = "https://jobs.lever.co/exemple-pharma/4f2a/apply"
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


AS_PLANNED = {str(i): {"file": [CV_NAME]} if kind == "attach" else value[0] if
              kind == "choose" and len(value) == 1 else value
              for i, (kind, value) in EXPECTED.items()}  # fmt: skip


def _filled_in(tmp_path: Path, engine: Engine, report: AgentResult, url: str = WORKDAY):
    """The fixture's step of a Workday form, planned, filled with the report and reviewed: the
    stored application, the review, the models, and the form gate's answer."""
    application_id = add_application(engine, state="answers_checked", form_url=url,
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=FIELDS)  # fmt: skip
    backend = Chrome(report, NO_PROBLEM, during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        gate = validate_and_authorize(client, application_id)
    return get_application(engine, application_id), review, backend, gate


def test_the_schools_languages_and_skills_of_workday_yaml_are_picked_as_written(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "workday.yaml").write_text(LABELS)

    application, review, backend, _ = _filled_in(tmp_path, engine, shown_report(29, **AS_PLANNED))

    assert application.state == "reviewed"
    assert planned_by_field(application) == EXPECTED
    assert [f["label"] for f in application.fill_fields or []][13:19] == [f["label"] for f in
                                                                         FIELDS[7:13]]  # fmt: skip
    sent = form_filler_input(backend)
    assert "choices" not in sent  # the form_filler picks none of them itself
    assert [a["value"] for a in sent["actions"] if a["field"] == 27] == [
        ["Python", "SQL", "Data Analysis"]
    ]
    assert "never a row that looks near" in backend.specs[0].system_prompt
    assert filled_by_field(application)[27]["value"] == ["Python", "SQL", "Data Analysis"]
    assert all(filled_by_field(application)[i]["unfilled"] is None for i in EXPECTED)
    assert {p["field"] for p in review["problems"]} == EMPTY_FIRST_JOB


def test_a_row_the_list_lacks_is_left_out_and_flagged_never_replaced_by_a_near_one(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "workday.yaml").write_text(LABELS)
    report = shown_report(29, **{**AS_PLANNED, "9": {"unfilled": "option_missing"},
                           "15": "Applied Mathematics",  # a near row, picked against the rule
                           "27": ["Python", "SQL", "Accounting"]})  # fmt: skip

    application, review, _, gate = _filled_in(tmp_path, engine, report)

    filled = filled_by_field(application)
    assert [(filled[i]["value"], filled[i]["unfilled"]) for i in (9, 15, 27)] == [
        (None, "option_missing"),
        (None, "option_missing"),
        (["Python", "SQL"], "option_missing"),
    ]
    assert planned_by_field(application) == EXPECTED  # a fill again asks for the same rows
    assert application.state == "reviewed"
    for label in ("Field of Study", "Type to Add Skills"):
        assert {"severity": "blocking", "field": label, "message": UNFILLED} in review["problems"]
    assert gate.status_code == 409
    assert get_application(engine, application.id).send_authorized_at is None


@pytest.mark.parametrize(("labels", "url"), [(None, WORKDAY), (LABELS, LEVER)])
def test_without_workday_yaml_or_off_workday_the_form_is_planned_as_before(
    tmp_path: Path, engine: Engine, labels: str | None, url: str
):
    if labels is not None:
        (tmp_path / "workday.yaml").write_text(labels)

    application, _, backend, _ = _filled_in(tmp_path, engine, shown_report(19), url)

    assert planned_by_field(application) == {18: ("attach", "cv")}
    assert application.fill_fields == FIELDS
    assert form_filler_input(backend)["choices"] == [17]  # the skills list, the form_filler's pick


def test_the_first_step_s_choices_of_workday_yaml_are_planned_by_code(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "workday.yaml").write_text(LABELS)
    application_id = add_application(engine, state="answers_checked", form_url=WORKDAY,
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=MY_INFORMATION)  # fmt: skip
    report = shown_report(5)
    report.output["choices"] = {"4": {"options": None, "rests_on": None}}
    backend = Chrome(report, NO_PROBLEM, during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    assert planned_by_field(get_application(engine, application_id)) == {
        0: ("choose", ["France (+33)"]), 1: ("choose", ["Mobile Phone"]),
        2: ("fill", "6 00 00 00 00"), 3: ("choose", ["Social Media"]),
    }  # fmt: skip
    assert form_filler_input(backend)["choices"] == [4]  # the question stays the form_filler's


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
    application_id = add_application(
        engine,
        state="answers_checked",
        form_url=WORKDAY,
        read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
        form_fields=CERTIFICATIONS,
    )
    with fill_client(
        tmp_path, Chrome(shown_report(3), NO_PROBLEM, during=opens_its_tab(engine))
    ) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    assert planned_by_field(get_application(engine, application_id)) == {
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
    application_id = add_application(
        engine,
        state="answers_checked",
        form_url=WORKDAY,
        read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
        form_fields=[device],
    )
    backend = Chrome(shown_report(1), NO_PROBLEM, during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    assert planned_by_field(get_application(engine, application_id)) == {0: ("choose", [picked])}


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
    application_id = add_application(engine, state="answers_checked", form_url=WORKDAY,
                                  read_in_chrome_at=datetime.now(UTC).replace(tzinfo=None),
                                  form_fields=FIELDS)  # fmt: skip
    backend = Chrome(shown_report(29, **AS_PLANNED), NO_PROBLEM, during=opens_its_tab(engine))
    review = f"/api/applications/{application_id}/review"
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        error = client.get(review).json()["fill_error"]
        stopped = get_application(engine, application_id)
        (tmp_path / "workday.yaml").write_text(LABELS)  # fixed, « Réessayer » plans it again
        plan_fill(client, application_id)
        ask_for_fills(client)

    assert "workday.yaml" in error
    assert not any(word in error for word in ("Institut", "grade", "Tres", "SQL"))
    assert (stopped.state, stopped.fill_plan, stopped.fill_fields) == (
        "answers_checked", None, None
    )  # fmt: skip
    retried = get_application(engine, application_id)
    assert (retried.state, retried.fill_error, planned_by_field(retried)) == (
        "reviewed",
        None,
        EXPECTED,
    )
    assert [spec.name for spec in backend.specs] == ["form_filler", "review"]  # one fill, after
