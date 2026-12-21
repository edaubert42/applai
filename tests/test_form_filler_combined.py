"""A single-file field asking for the CV and the letter together (#926): Filling attaches one
PDF holding the CV pages then the letter pages, and Review lists the field as holding both. The
real app, SQLite, hook, letter rendering and PDFs; the models are mocked."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from chrome_filling import CV_NAME, ask_for_fills, fill_client, opens_its_tab, plan_fill
from combined_file import COMBINED_NAME, CV_PAGES, CV_SIZE, cv_pdf
from combined_file import profile as profile  # fixture
from pypdf import PdfReader
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_form_reader import (  # type: ignore[import-not-found]
    NAME,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult, Usage
from applai.models import DraftAnswer

BOTH: dict[str, Any] = {"label": "CV et lettre de motivation", "type": "file", "required": True,
                        "options": []}  # fmt: skip
CV_ONLY: dict[str, Any] = {**BOTH, "label": "Votre CV"}
LETTER = "Madame, Monsieur,\n\nLe suivi des données de Brightlake m'intéresse.\n\nCordialement,"
USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)


def _checked(engine: Engine, field: dict[str, Any], letter: bool = True) -> int:
    """An application read in Chrome, its letter for the lone file field accepted at the gate."""
    read_at = datetime.now(UTC).replace(tzinfo=None)
    application_id = _application(engine, state="answers_checked", form_fields=[NAME, field],
                                  read_in_chrome_at=read_at)  # fmt: skip
    if letter:
        with Session(engine) as session, session.begin():
            session.add(DraftAnswer(user_id=1, application_id=application_id, agent_run_id=None,
                                    kind="cover_letter", field_index=1, label=field["label"],
                                    sentences=[], text=LETTER, status="accepted"))  # fmt: skip
    return application_id


def _filled(*files: str) -> AgentResult:
    fields = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
              {"field": 1, "value": None, "file": list(files), "unfilled": None}]  # fmt: skip
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=USAGE)


def _attached(spec_input: str) -> list[tuple[int, str]]:
    actions = json.loads(spec_input)["actions"]
    return [(a["field"], Path(a["value"]).name) for a in actions if a["kind"] == "attach"]


def _pages_uploaded(seen: list[list[tuple[float, float]]], engine: Engine):
    """A run in Chrome whose uploads' page sizes are kept in seen, one list per file."""
    opens = opens_its_tab(engine)

    def during(settings: Path) -> None:
        for copy in json.loads((settings.parent / "chrome-hook-state.json").read_text())["uploads"]:
            reader = PdfReader(copy)
            seen.append([(float(p.mediabox.width), float(p.mediabox.height)) for p in reader.pages])
        opens(settings)

    return during


def test_a_field_asking_for_the_cv_and_the_letter_gets_one_pdf_the_cv_pages_then_the_letter(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, BOTH)
    seen: list[list[tuple[float, float]]] = []
    backend = Chrome(_filled(COMBINED_NAME), NO_PROBLEM, during=_pages_uploaded(seen, engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)

    [filler, _] = backend.specs
    assert _attached(filler.input) == [(1, COMBINED_NAME)]
    [pages] = [s for s in seen if len(s) > CV_PAGES]  # the one file the field is given
    assert pages[:CV_PAGES] == [(CV_SIZE, CV_SIZE)] * CV_PAGES  # the CV's pages first
    letter = pages[CV_PAGES:]
    assert letter and all(round(w) == 595 and round(h) == 842 for w, h in letter)  # then A4


def test_review_lists_the_field_as_holding_the_cv_and_the_letter_and_flags_neither(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, BOTH)
    backend = Chrome(_filled(COMBINED_NAME), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    field = review["fields"][1]
    assert (field["file"], field["slots"]) == ([COMBINED_NAME], ["cv", "cover_letter"])
    assert (review["state"], review["problems"]) == ("reviewed", [])


def test_a_field_asking_for_the_cv_alone_gets_the_cv_alone(tmp_path: Path, engine: Engine):
    application_id = _checked(engine, CV_ONLY, letter=False)
    backend = Chrome(_filled(CV_NAME), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    [filler, _] = backend.specs
    assert _attached(filler.input) == [(1, CV_NAME)]
    assert (review["fields"][1]["slots"], review["problems"]) == (["cv"], [])


def test_a_combined_pdf_that_cannot_be_built_is_recorded_attaches_nothing_and_a_retry_builds_it(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, BOTH)
    (tmp_path / "cv.pdf").write_bytes(b"%PDF-1.4 not a document")  # the CV cannot be read
    backend = Chrome(_filled(COMBINED_NAME), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        failed = _get(engine, application_id)
        runs_after_failure = len(backend.specs)
        (tmp_path / "cv.pdf").write_bytes(cv_pdf())  # mended
        plan_fill(client, application_id)
        ask_for_fills(client)

    assert (failed.state, failed.fill_error, failed.filled_fields) == (
        "answers_checked", "fill_agent_failed", None)  # fmt: skip
    assert runs_after_failure == 0  # no file was given to the agent: nothing uploaded
    [filler, _] = backend.specs
    assert _attached(filler.input) == [(1, COMBINED_NAME)]  # the retry builds it, uploaded once
    assert _get(engine, application_id).fill_error is None
