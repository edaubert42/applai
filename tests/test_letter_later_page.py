"""A letter slot on a page the form_reader did not reach (#919): the form_filler meets it, the page
joins the form, Review flags the slot, Drafting writes the letter at that page's own answers gate,
and the next fill attaches it. The real app, SQLite, hook, letter rendering and PDFs; the models
are mocked."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from letters import padded
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_form_filler import (  # type: ignore[import-not-found]
    CV_NAME,
    _client,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_filler_combined import COMBINED_NAME  # type: ignore[import-not-found]
from test_form_filler_combined import profile as profile  # type: ignore[import-not-found]
from test_form_reader import (  # type: ignore[import-not-found]
    NAME,
    WHY,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
)
from test_form_reader import engine as engine  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind, Usage
from applai.models import Application, DraftAnswer, StateChange
from applai.pipeline.review import review_in_background

USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)
WHY_TEXT = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
LETTER_NAME = "Lettre_de_motivation_Jeanne_Dupont.pdf"
# Workday's step 2, « Mon expérience »: one file field, for the CV and the letter together.
BOTH: dict[str, Any] = {"label": "Merci de joindre votre CV ET Lettre de motivation",
                        "type": "file", "required": False, "options": [], "page": 2}  # fmt: skip
FILES: dict[str, Any] = {"label": "Déposer des fichiers", "type": "file", "required": False,
                         "options": [], "multiple": True, "page": 2}  # fmt: skip
SLOTS = {"one file": (BOTH, [COMBINED_NAME]), "several files": (FILES, [CV_NAME, LETTER_NAME])}
LETTER_MISSING = [{"severity": "blocking", "field": BOTH["label"], "message": "letter_missing"}]


def _checked(engine: Engine) -> int:
    """Jeanne Dupont's application, step 1 read in Chrome alone, its answer checked."""
    read_at = datetime.now(UTC).replace(tzinfo=None)
    application_id = _application(engine, state="answers_checked", form_fields=[NAME, WHY],
                                  read_in_chrome_at=read_at)  # fmt: skip
    with Session(engine) as session, session.begin():
        session.add(DraftAnswer(user_id=1, application_id=application_id, agent_run_id=None,
                                kind="question", field_index=1, label=WHY["label"],
                                sentences=[], text=WHY_TEXT, status="accepted"))  # fmt: skip
    return application_id


def _filled(unread: list[dict[str, Any]], files: list[str] | None = None) -> AgentResult:
    """The form_filler's run: step 1 filled, the letter slot's files when it was sent, and the
    fields it met past the fields it was sent."""
    fields: list[dict[str, Any]] = [
        {"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
        {"field": 1, "value": WHY_TEXT, "file": None, "unfilled": None},
    ]
    if files is not None:
        unfilled = None if files else "refused"
        fields.append({"field": 2, "value": None, "file": files, "unfilled": unfilled})
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": unread},
                       usage=USAGE)  # fmt: skip


def _drafted() -> list[AgentResult]:
    """Drafting's run writing the letter alone, then the judge's."""
    letter = padded([[{"text": "Le suivi des données de Brightlake m'intéresse.",
                       "facts": ["F1"]}]] * 3)  # fmt: skip
    judged = {"verdicts": [{"supported": True, "reason": None}] * 3}
    return [AgentResult(output={"answers": {}, "cover_letter": letter, "formal": False},
                        usage=Usage(model="claude-opus-5-5")),
            AgentResult(output=judged, usage=Usage(model="claude-haiku-5-5"))]  # fmt: skip


def _check_answers(client: TestClient, application_id: int) -> list[tuple[int, str]]:
    """The candidate accepts every answer of the gate and closes it: those answers."""
    path = f"/api/applications/{application_id}"
    answers = client.get(f"{path}/draft").json()["answers"]
    for answer in answers:
        assert client.post(f"{path}/draft/{answer['id']}", json={"decision": "accept"}).is_success
    assert client.post(f"{path}/answers-checked").status_code == 204
    return [(answer["field_index"], answer["kind"]) for answer in answers]


def _letters(engine: Engine) -> int:
    """The cover letters drafted."""
    with Session(engine) as session:
        letters = select(DraftAnswer).where(DraftAnswer.kind == "cover_letter")
        return len(session.scalars(letters).all())


@pytest.mark.parametrize("slot", SLOTS)
def test_a_letter_slot_on_an_unread_page_gets_a_letter_drafted_and_attached_there(
    tmp_path: Path, engine: Engine, slot: str
):
    field, files = SLOTS[slot]
    application_id = _checked(engine)
    backend = Chrome(_filled([field]), NO_PROBLEM, *_drafted(), _filled([], files), NO_PROBLEM,
                     during=opens_its_tab(engine))  # fmt: skip
    review = f"/api/applications/{application_id}/review"

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        first = client.get(review).json()
        drafted = _get(engine, application_id)
        checked = _check_answers(client, application_id)
        _fills(client)
        second = client.get(review).json()

    assert drafted.form_fields == [{**NAME, "page": 1}, {**WHY, "page": 1}, field]
    assert (drafted.state, drafted.unread_fields) == ("drafted", [])
    drafting = next(spec for spec in backend.specs if spec.name == "drafting")
    sent = json.loads(drafting.input)
    assert (sent["questions"], sent["cover_letter"]["field"]) == ([], 2)  # that page alone
    assert checked == [(2, "cover_letter")]  # its own gate: step 1's answer was checked before
    attached = [(a["field"], a["value"]) for a in _get(engine, application_id).fill_plan or []
                if a["kind"] == "attach"]  # fmt: skip
    assert attached == [(2, "cv"), (2, "cover_letter")]
    assert first["problems"] == [{**LETTER_MISSING[0], "field": field["label"]}]
    assert (second["state"], second["problems"]) == ("reviewed", [])


def test_an_entry_the_site_left_in_error_on_page_1_stays_unread_and_the_letter_page_joins(
    tmp_path: Path, engine: Engine
):
    entry = {**BOTH, "label": "Title", "type": "text", "required": True, "page": 1}
    entry["error"] = "This field is required"
    application_id = _checked(engine)
    run = [_filled([entry, BOTH]), NO_PROBLEM, *_drafted()]
    backend = Chrome(*run, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    drafted = _get(engine, application_id)
    assert drafted.form_fields == [{**NAME, "page": 1}, {**WHY, "page": 1}, BOTH]
    assert (drafted.state, drafted.unread_fields) == ("drafted", [entry])


def test_a_letter_drafted_at_its_page_passes_fast_applys_answers_gate_and_plans_the_fill(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    with Session(engine) as session, session.begin():
        session.get_one(Application, application_id).fast_apply_at = datetime(2026, 12, 7, 9, 0)
        for answer in session.scalars(select(DraftAnswer)):
            answer.judge_issues = []  # step 1's answer, judged clean
    backend = Chrome(_filled([BOTH]), NO_PROBLEM, *_drafted(), during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    with Session(engine) as session:
        query = select(StateChange).where(StateChange.application_id == application_id)
        moves = [(c.to_state, c.actor) for c in session.scalars(query.order_by(StateChange.id))]
    assert moves[-2:] == [("drafted", "drafting"), ("answers_checked", "fast_apply")]
    application = _get(engine, application_id)
    assert (application.fast_apply_stopped, application.fill_plan is not None) == (None, True)


def test_review_blocks_the_slot_until_it_holds_the_letter_and_drafts_no_second_letter(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = Chrome(_filled([BOTH]), NO_PROBLEM, *_drafted(), _filled([], []), NO_PROBLEM,
                     during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        _check_answers(client, application_id)
        _fills(client)  # the upload is refused: the slot stays empty
        refused = client.post(f"/api/applications/{application_id}/form-checked", json={})

    application = _get(engine, application_id)
    cv_missing = {**LETTER_MISSING[0], "message": "cv_missing"}  # the one PDF holds both
    assert (application.state, application.review_problems) == (
        "reviewed", [cv_missing, *LETTER_MISSING])  # fmt: skip
    assert refused.status_code == 409
    assert (_letters(engine), len(backend.specs)) == (1, 6)  # no Drafting run again


def test_an_unread_page_with_no_letter_slot_drafts_nothing_and_blocks_nothing_new(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    diplomas = {**BOTH, "label": "Diplômes"}
    backend = Chrome(_filled([diplomas]), NO_PROBLEM, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    application = _get(engine, application_id)
    assert (application.state, application.form_fields) == ("reviewed", [NAME, WHY])
    assert application.unread_fields == [diplomas]
    assert application.review_problems == [
        {"severity": "warning", "field": "Diplômes", "message": "unread_field:2"}]  # fmt: skip
    assert ([spec.name for spec in backend.specs], _letters(engine)) == (
        ["form_filler", "review"], 0)  # fmt: skip


def test_a_form_read_at_once_with_its_letter_slot_empty_is_reviewed_and_not_drafted_again(
    tmp_path: Path, engine: Engine
):
    slot = {**BOTH, "label": "Lettre de motivation", "type": "textarea"}
    slot.pop("page")
    read_at = datetime.now(UTC).replace(tzinfo=None)
    application_id = _application(engine, state="answers_checked", form_fields=[NAME, WHY, slot],
                                  read_in_chrome_at=read_at)  # fmt: skip
    backend = Chrome(_filled([], []), NO_PROBLEM, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    application = _get(engine, application_id)
    assert application.state == "reviewed"
    assert ([spec.name for spec in backend.specs], _letters(engine)) == (
        ["form_filler", "review"], 0)  # fmt: skip


def test_a_failed_drafting_of_the_page_is_kept_fills_nothing_and_a_retry_drafts_it_once(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    down = AgentError("drafting", FailureKind.TIMEOUT)
    backend = Chrome(_filled([BOTH]), NO_PROBLEM, down, *_drafted(), during=opens_its_tab(engine))
    path = f"/api/applications/{application_id}"

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        failed = _get(engine, application_id)
        _fills(client)  # the old plan is gone: nothing to fill until the page's gate
        retried = client.post(f"{path}/draft").status_code

    assert (failed.state, failed.fill_plan, failed.review_problems) == (
        "form_captured", None, LETTER_MISSING)  # fmt: skip
    assert failed.draft_error is not None
    assert (retried, len(backend.hooks)) == (202, 1)
    application = _get(engine, application_id)
    assert (application.state, application.draft_error, _letters(engine)) == ("drafted", None, 1)


class _Overlapping(Chrome):
    """The models, where a second Review of the same fill runs while the first one's model call
    is under way, as the supervisor's retry may start it."""

    def __init__(self, engine: Engine, data_dir: Path, application_id: int) -> None:
        super().__init__(_filled([BOTH]), NO_PROBLEM, *_drafted(), NO_PROBLEM,
                         during=opens_its_tab(engine))  # fmt: skip
        self.engine, self.data_dir, self.application_id = engine, data_dir, application_id
        self.nested = False

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "review" and not self.nested:
            self.nested = True
            review_in_background(self.engine, self.data_dir, AgentRunner(self),
                                 self.application_id, lambda: datetime.now(UTC))  # fmt: skip
        return super().run(spec)


def test_two_overlapping_reviews_of_the_fill_move_it_once_and_draft_one_letter(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine)
    backend = _Overlapping(engine, tmp_path, application_id)

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)

    with Session(engine) as session:
        moved = select(StateChange).where(StateChange.from_state == "reviewed",
                                          StateChange.to_state == "form_captured")  # fmt: skip
        moves = session.scalars(moved).all()
    application = _get(engine, application_id)
    assert (application.state, len(moves), _letters(engine)) == ("drafted", 1, 1)
    assert [spec.name for spec in backend.specs].count("drafting") == 1
