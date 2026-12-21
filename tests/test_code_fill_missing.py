"""A row of workday.yaml no option of the site offers (#1128): the extension reports it
option_missing, copilot's status lists it with the labels tried, and on Workday it no longer
stops code from turning the page. In the real app on a real database; the models are mocked.

Paths that read an option_missing report covered here: the next post on a Workday page (turn,
the form_filler waits), the page showing « Submit » (the form stored filled, the field unfilled),
copilot's status. Off Workday it stays the form_filler's, as before; reopen, retry and the
supervisor clear every report (test_code_fill.py); overlapping reports merge
(test_code_fill_blocks.py)."""

from pathlib import Path
from typing import Any

from chrome_reading import EXTENSION, Chrome, get_application
from code_filling import code_fill_client, filler_inputs, read_field, read_locks, report_fills
from code_filling import engine as engine  # fixture
from sqlalchemy import Engine
from workday_pages import JOB, post_workday_page, start_workday, workday_answer

CERTIFICATIONS = "Certifications"
PAGE = [  # « My Experience », a certification's name a search list (no options read)
    read_field("Certification", "select") | {"section": CERTIFICATIONS, "required": False},
    read_field("Issued Date", "month") | {"section": CERTIFICATIONS, "required": False},
]
ROWS = "certifications:\n  - {name: [Example Cert, Example Certificate], issued: '03/2026'}\n"
TRIED = ["Example Cert", "Example Certificate"]
CERTIFICATION = {
    "field": 0,
    "label": "Certification",
    "kind": "choose",
    "value": ["Example Cert"],
    "alternatives": [["Example Certificate"]],
}


def _missing_reported(client: Any, tmp_path: Path) -> int:
    """A Workday page read by code, planned, its certification reported option_missing."""
    (tmp_path / "workday.yaml").write_text(ROWS, encoding="utf-8")
    aid = start_workday(client)
    post_workday_page(client, aid, PAGE)  # captured: Drafting and the plan run after it
    fill = post_workday_page(client, aid, PAGE)
    assert fill.json()["actions"] == [
        CERTIFICATION,
        {"field": 1, "label": "Issued Date", "kind": "fill", "value": "03/2026"},
    ]
    assert report_fills(client, aid, {0: "option_missing", 1: "held"}).status_code == 204
    read_locks(client)
    return aid


def _missing(client: Any) -> list[dict[str, Any]]:
    status = client.get("/api/browser/copilot", params={"url": JOB}, headers=EXTENSION)
    assert status.status_code == 200, status.text
    return status.json()["missing"]


def test_a_certification_no_option_holds_is_listed_by_the_status_and_the_page_turns(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with code_fill_client(tmp_path, backend) as client:
        aid = _missing_reported(client, tmp_path)
        turn = workday_answer(post_workday_page(client, aid, PAGE))
        missing = _missing(client)

    application = get_application(engine, aid)
    assert turn == "turn"
    assert missing == [{"label": "Certification", "tried": TRIED}]
    assert application.code_fill_reports == {"1:0": "option_missing", "1:1": "held"}
    assert filler_inputs(backend) == []  # code turns the page: no form_filler


def test_at_the_page_showing_submit_the_field_option_missing_is_stored_unfilled(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _missing_reported(client, tmp_path)
        done = workday_answer(post_workday_page(client, aid, PAGE, send=True))

    application = get_application(engine, aid)
    assert (done, application.state) == ("done", "filled")
    assert application.filled_fields == [
        {"field": 0, "value": None, "file": None, "unfilled": "option_missing"},
        {"field": 1, "value": "03/2026", "file": None, "unfilled": None},
    ]
