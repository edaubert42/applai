"""A fictional Workday tenant's steps and the labels of its workday.yaml, with what the Workday
filling tests read of a plan, a fill and what the form_filler was sent."""

import json
from pathlib import Path
from typing import Any

from chrome_filling import USAGE
from chrome_reading import Chrome

from applai.agents import AgentResult

# A fictional Workday tenant's « My Experience » step, as the form_reader reads it: one block
# of each section, and a skills list outside them.
FIELDS: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "workday_my_experience.json").read_text()
)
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


def shown_report(count: int, **shown: Any) -> AgentResult:
    """The form_filler's report on count fields to fill, the page showing values by number."""
    fields: list[dict[str, Any]] = []
    for i in range(count):
        value = shown.get(str(i))
        fields.append({"field": i, "value": None, "file": None, "unfilled": None,
                       **(value if isinstance(value, dict) else {"value": value})})  # fmt: skip
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=USAGE)


def planned_by_field(application: Any) -> dict[int, tuple[str, Any]]:
    plan: list[dict[str, Any]] = application.fill_plan or []
    return {a["field"]: (a["kind"], a["value"]) for a in plan}


def form_filler_input(backend: Chrome) -> dict[str, Any]:
    [spec] = [spec for spec in backend.specs if spec.name == "form_filler"]
    return json.loads(spec.input)


def filled_by_field(application: Any) -> dict[int, dict[str, Any]]:
    filled: list[dict[str, Any]] = application.filled_fields or []
    return {f["field"]: f for f in filled}
