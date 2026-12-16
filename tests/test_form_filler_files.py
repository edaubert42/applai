"""A lone file field that takes several files (#905): the form_filler attaches the CV then the
cover letter there, and Review checks each by its file name. The real app, SQLite and hook; the
models are mocked."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    CV_NAME,
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_reader import (  # type: ignore[import-not-found]
    EXTENSION,
    NAME,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult, Usage
from applai.models import DraftAnswer, Label
from applai.texts.drafting import AnswerStatus

FILES: dict[str, Any] = {"label": "Déposer des fichiers", "type": "file", "required": True,
                         "options": [], "multiple": True}  # fmt: skip
LETTER_NAME = "Lettre_de_motivation_Jeanne_Dupont.pdf"
LETTER = "Madame, Monsieur,\n\nLe suivi des données de Brightlake m'intéresse.\n\nCordialement,"
USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)


@pytest.fixture(autouse=True)
def profile(tmp_path: Path) -> None:
    """The fictional candidate's profile, with a CV to attach."""
    write_profile_without_cv_sources(tmp_path)
    with (tmp_path / "profile.yaml").open("a") as written:
        written.write("cv: cv.pdf\n")
    (tmp_path / "cv.pdf").write_bytes(b"%PDF-1.4 the fictional candidate's CV")


def _checked(engine: Engine) -> int:
    """An application read in Chrome, its letter for the lone field accepted at the gate."""
    read_at = datetime.now(UTC).replace(tzinfo=None)
    application_id = _application(engine, state="answers_checked", form_fields=[NAME, FILES],
                                  read_in_chrome_at=read_at)  # fmt: skip
    with Session(engine) as session, session.begin():
        session.add(DraftAnswer(user_id=1, application_id=application_id, agent_run_id=None,
                                kind="cover_letter", field_index=1, label=FILES["label"],
                                sentences=[], text=LETTER, status="accepted"))  # fmt: skip
    return application_id


def _filled(*files: str, unfilled: str | None = None) -> AgentResult:
    """The form_filler's run: the name typed, and the files the lone field holds."""
    fields = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
              {"field": 1, "value": None, "file": list(files), "unfilled": unfilled}]  # fmt: skip
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=USAGE)


def _attached(spec_input: str) -> list[tuple[int, str]]:
    """The files a form_filler run is told to attach, by their field and served name."""
    actions = json.loads(spec_input)["actions"]
    return [(a["field"], Path(a["value"]).name) for a in actions if a["kind"] == "attach"]


def test_the_cv_then_the_letter_are_attached_to_the_one_field_and_review_lists_both(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled(CV_NAME, LETTER_NAME), NO_PROBLEM, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        planned = _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    [filler, _] = backend.specs
    assert planned == 202
    assert _attached(filler.input) == [(1, CV_NAME), (1, LETTER_NAME)]
    assert backend.hooks[0]["readable"] == [f"uploads/{CV_NAME}", f"uploads/{LETTER_NAME}"]
    field = review["fields"][1]
    assert (field["file"], field["slots"]) == ([CV_NAME, LETTER_NAME], ["cv", "cover_letter"])
    assert (review["state"], review["problems"]) == ("reviewed", [])


def test_a_letter_upload_that_failed_blocks_moves_nothing_and_a_fill_again_adds_it_alone(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled(CV_NAME, unfilled="refused"), NO_PROBLEM,
                     _filled(CV_NAME, LETTER_NAME), NO_PROBLEM,
                     during=opens_its_tab(engine))  # fmt: skip
    path = f"/api/applications/{application_id}"

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"{path}/review").json()
        checked = client.post(f"{path}/form-checked", json={}).status_code
        stayed = _get(engine, application_id)
        again = client.post(f"{path}/fill-again").status_code
        _fills(client)  # « Reprendre la candidature »: the next ask fills it once more
        reviewed = client.get(f"{path}/review").json()
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    assert review["fields"][1]["file"] == [CV_NAME]
    assert review["problems"] == [
        {"severity": "blocking", "field": FILES["label"], "message": "letter_missing"}]  # fmt: skip
    assert (checked, stayed.state, again) == (409, "reviewed", 204)
    first, second = [spec for spec in backend.specs if spec.name == "form_filler"]
    assert _attached(first.input) == _attached(second.input) == [(1, CV_NAME), (1, LETTER_NAME)]
    told = " ".join(second.system_prompt.split())
    assert "a file the field already holds is attached: never upload it again" in told
    assert (reviewed["fields"][1]["file"], reviewed["problems"]) == ([CV_NAME, LETTER_NAME], [])
    assert sends == []  # nothing sent
    with Session(engine) as session:
        assert session.scalars(select(Label)).all() == []  # the form gate recorded nothing


def test_a_lone_field_holding_only_the_cv_is_missing_the_letter_emptied_at_the_gate(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    with Session(engine) as session, session.begin():
        draft = session.scalars(select(DraftAnswer)).one()
        draft.status = AnswerStatus.CLEARED  # the candidate emptied the letter at the gate
    backend = Chrome(_filled(CV_NAME), NO_PROBLEM, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
        checked = client.post(f"/api/applications/{application_id}/form-checked", json={})

    assert review["fields"][1]["slots"] == ["cv"]
    assert review["problems"] == [
        {"severity": "blocking", "field": FILES["label"], "message": "letter_missing"}]  # fmt: skip
    assert (checked.status_code, _get(engine, application_id).state) == (409, "reviewed")
