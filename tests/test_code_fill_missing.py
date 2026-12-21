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

from sqlalchemy import Engine
from test_code_fill import (  # type: ignore[import-not-found]
    EXTENSION,
    Chrome,
    _client,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _filler_inputs,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _locks,  # pyright: ignore[reportPrivateUsage]
    _report,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import engine as engine  # type: ignore[import-not-found]  # fixture
from test_code_fill_pages import (  # type: ignore[import-not-found]
    JOB,
    _answer,  # pyright: ignore[reportPrivateUsage]
    _post,  # pyright: ignore[reportPrivateUsage]
    _start_workday,  # pyright: ignore[reportPrivateUsage]
)

CERTIFICATIONS = "Certifications"
PAGE = [  # « My Experience », a certification's name a search list (no options read)
    _field("Certification", "select") | {"section": CERTIFICATIONS, "required": False},
    _field("Issued Date", "month") | {"section": CERTIFICATIONS, "required": False},
]
ROWS = "certifications:\n  - {name: [Example Cert, Example Certificate], issued: '03/2026'}\n"
TRIED = ["Example Cert", "Example Certificate"]
CERTIFICATION = {"field": 0, "label": "Certification", "kind": "choose", "value": ["Example Cert"],
                 "alternatives": [["Example Certificate"]]}  # fmt: skip


def _missing_reported(client: Any, tmp_path: Path) -> int:
    """A Workday page read by code, planned, its certification reported option_missing."""
    (tmp_path / "workday.yaml").write_text(ROWS, encoding="utf-8")
    aid = _start_workday(client)
    _post(client, aid, PAGE)  # captured: Drafting and the plan run after it
    fill = _post(client, aid, PAGE)
    assert fill.json()["actions"] == [
        CERTIFICATION,
        {"field": 1, "label": "Issued Date", "kind": "fill", "value": "03/2026"},
    ]
    assert _report(client, aid, {0: "option_missing", 1: "held"}).status_code == 204
    _locks(client)
    return aid


def _missing(client: Any) -> list[dict[str, Any]]:
    status = client.get("/api/browser/copilot", params={"url": JOB}, headers=EXTENSION)
    assert status.status_code == 200, status.text
    return status.json()["missing"]


def test_a_certification_no_option_holds_is_listed_by_the_status_and_the_page_turns(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        aid = _missing_reported(client, tmp_path)
        turn = _answer(_post(client, aid, PAGE))
        missing = _missing(client)

    application = _get(engine, aid)
    assert turn == "turn"
    assert missing == [{"label": "Certification", "tried": TRIED}]
    assert application.code_fill_reports == {"1:0": "option_missing", "1:1": "held"}
    assert _filler_inputs(backend) == []  # code turns the page: no form_filler


def test_at_the_page_showing_submit_the_field_option_missing_is_stored_unfilled(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome()) as client:
        aid = _missing_reported(client, tmp_path)
        done = _answer(_post(client, aid, PAGE, send=True))

    application = _get(engine, aid)
    assert (done, application.state) == ("done", "filled")
    assert application.filled_fields == [
        {"field": 0, "value": None, "file": None, "unfilled": "option_missing"},
        {"field": 1, "value": "03/2026", "file": None, "unfilled": None},
    ]

