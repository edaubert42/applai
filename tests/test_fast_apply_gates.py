"""Fast apply passes an application's gates on its own while it is clean, with actor fast_apply
and no label, stops at the first problem, and the extension sends it as any send (ADR 0012).
Real SQLite, migrations and app; the extension's routes driven as in test_filling."""

from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from letters import padded
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session
from test_cv_tailoring import BULLETS, _change, _tailored  # type: ignore[import-not-found]
from test_filling import ANSWER, EXTENSION, EXTENSION_ID, FORM, IDENTITY, NOON, QUESTION, REMOTE
from test_filling import data_dir as data_dir  # fixture
from test_filling import engine as engine  # fixture
from test_filling_cv import FRENCH, _sources  # type: ignore[import-not-found]
from test_form_filler import filled_in_chrome  # type: ignore[import-not-found]
from test_notion import NOTION_YAML, TOKEN, FakeNotion
from test_notion import notion as notion  # fixture

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.apply.fast_apply import pass_form_gate
from applai.database import open_database
from applai.form.review_form import review_form
from applai.models import Application, CvChange, DraftAnswer, Label, Offer, StateChange, Supervision
from applai.orchestrator import Actor, move
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile
from applai.watch.scan import Watch

FIELDS = [*IDENTITY, QUESTION]  # the question is field 6
FILLED = [*({"field": i, "value": "Jeanne"} for i in range(5)),
          {"field": 5, "file": ["CV_Jeanne_Dupont.pdf"]},
          {"field": 6, "value": ANSWER}]  # fmt: skip
PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"}]
SHOWN_DEFAULT = {"field": 7, "value": "Oui"}  # Télétravail, after the question
LEFT_BLANK = {"field": 7, "label": REMOTE["label"], "options": None, "rests_on": None, "text": None}


def _result(output: dict[str, Any]) -> AgentResult:
    usage = Usage(model="claude-opus-5-5", duration_ms=1, input_tokens=1, output_tokens=1)
    return AgentResult(output=output, usage=usage)


DRAFTED = _result({"answers": {"6": [{"text": ANSWER, "facts": ["F3"]}]}})
MISSING = _result({"answers": {"6": {"missing": "Les faits ne disent pas pourquoi."}}})
SUPPORTED = _result({"verdicts": [{"supported": True, "reason": None}]})
FLAGGED = _result({"verdicts": [{"supported": False, "reason": "Les 120 entrepôts ?"}]})
CLEAN = _result({"problems": []})


@pytest.fixture
def cv_dir(tmp_path: Path) -> Iterator[tuple[Path, Engine]]:
    """The demo profile with its French CV source and photo rule: CV tailoring runs."""
    directory = tmp_path / "tailoring"
    directory.mkdir()
    rule = "cv_photo_rule: Une photo pour les entreprises françaises, sinon aucune.\n"
    (directory / "profile.yaml").write_text(f"{profile_without_cv_sources()}\n{rule}")
    (directory / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    _sources(directory, "fr")
    engine = open_database(directory)
    yield directory, engine
    engine.dispose()


def _fast_applying(engine: Engine, state: str = "created", **values: Any) -> int:
    """An application of the fictional Pivoine Analytics with fast apply on, put in state."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics", description=FRENCH,
                      contract="CDI", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM,
                                  fast_apply_at=datetime(2026, 11, 20, 9, 0), **values)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _drafted(engine: Engine, data_dir: Path, *results: AgentResult) -> int:
    """A fast-apply application drafted by Drafting from form_captured: its answers gate."""
    application_id = _fast_applying(engine, "form_captured", form_fields=FIELDS)
    runner = AgentRunner(FakeBackend(results))
    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)
    return application_id


def _reviewed(engine: Engine, data_dir: Path, *problems: dict[str, str], **values: Any) -> int:
    """A fast-apply application reviewed by Review from filled: its form gate."""
    stored = {"form_fields": FIELDS, "filled_fields": FILLED, "fill_plan": PLAN, **values}
    application_id = _fast_applying(engine, "filled", **stored)
    runner = AgentRunner(FakeBackend([_result({"problems": list(problems)})]))
    review_form(runner, engine, data_dir, application_id, load_profile(data_dir), lambda: NOON)
    return application_id


@contextmanager
def _client(data_dir: Path, *results: AgentResult) -> Generator[TestClient]:
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(FakeBackend(results)), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _moves(engine: Engine, application_id: int) -> list[tuple[str | None, str, str]]:
    with Session(engine) as session:
        query = select(StateChange).where(StateChange.application_id == application_id)
        return [(c.from_state, c.to_state, c.actor)
                for c in session.scalars(query.order_by(StateChange.id))]  # fmt: skip


def _stopped_at(data_dir: Path, engine: Engine, application_id: int, state: str) -> str | None:
    """The application waits at its gate in state, its send not authorized: its stop code."""
    application = _get(engine, application_id)
    assert (application.state, application.send_authorized_at) == (state, None)
    with _client(data_dir) as client:
        waiting = client.get("/api/applications").json()["waiting"]
    return next(row["fast_apply_stopped"] for row in waiting if row["id"] == application_id)


def test_a_clean_fast_apply_application_passes_its_gates_and_the_extension_sends_it(
    data_dir: Path, engine: Engine
):
    application_id = _fast_applying(engine)
    with Session(engine) as session, session.begin():  # its form read, as the form_reader stores it
        application = session.get_one(Application, application_id)
        application.form_fields = FIELDS
        move(session, application, "form_captured", Actor.FORM_CAPTURE)
    runner = AgentRunner(FakeBackend([DRAFTED, SUPPORTED]))
    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)

    filled_in_chrome(engine, data_dir, application_id, FILLED, CLEAN)
    with _client(data_dir) as client:
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()
        assert sends == [{"application_id": application_id, "url": FORM}]
        assert client.post(f"/api/browser/sends/{application_id}",
                           headers=EXTENSION).status_code == 204  # fmt: skip

    application = _get(engine, application_id)
    assert (application.state, application.fast_apply_stopped) == ("sent", None)
    assert _moves(engine, application_id) == [
        ("created", "form_captured", "form_capture"), ("form_captured", "drafted", "drafting"),
        ("drafted", "answers_checked", "fast_apply"), ("answers_checked", "filled", "filling"),
        ("filled", "reviewed", "review"), ("reviewed", "form_checked", "fast_apply"),
        ("form_checked", "validated", "fast_apply"), ("validated", "sent", "candidate"),
    ]  # fmt: skip


@pytest.mark.parametrize(
    ("results", "code"),
    [((DRAFTED, FLAGGED), "judge_warning"), ((MISSING,), "answer_missing")],
)
def test_an_answer_not_clean_stops_fast_apply_at_the_answers_gate(
    data_dir: Path, engine: Engine, results: tuple[AgentResult, ...], code: str
):
    application_id = _drafted(engine, data_dir, *results)

    assert _stopped_at(data_dir, engine, application_id, "drafted") == code
    with Session(engine) as session:
        statuses = session.scalars(select(DraftAnswer.status)).all()
    assert statuses == ["pending" if code == "judge_warning" else "missing"]


def test_a_warning_on_the_whole_answer_stops_fast_apply_at_the_answers_gate(
    data_dir: Path, engine: Engine
):
    job: dict[str, Any] = {"label": "Poste actuel", "type": "text", "required": True}
    application_id = _fast_applying(engine, "form_captured", form_fields=[*IDENTITY, job])
    sentence = _result({"answers": {"6": [{"text": ANSWER, "facts": ["F3"]}]}})
    runner = AgentRunner(FakeBackend([sentence, SUPPORTED]))  # the model flags nothing

    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)

    assert _stopped_at(data_dir, engine, application_id, "drafted") == "judge_warning"
    with Session(engine) as session:
        answer = session.scalars(select(DraftAnswer)).one()
    assert (answer.status, answer.judge_issues) == (
        "pending", [{"sentence": None, "reason": "short_value"}],
    )  # fmt: skip


@pytest.mark.parametrize(
    ("named", "issues"),
    [("Brightlake", []), ("Northwind", [{"sentence": None, "reason": "company_not_named"}])],
)
def test_a_letter_naming_the_company_without_its_legal_form_passes_the_answers_gate(
    data_dir: Path, engine: Engine, named: str, issues: list[dict[str, Any]]
):
    letter: dict[str, Any] = {"label": "Lettre de motivation", "type": "textarea"}
    application_id = _fast_applying(engine, "form_captured", form_fields=[*IDENTITY, letter])
    with Session(engine) as session, session.begin():
        session.execute(update(Offer).values(company="Brightlake SAS"))
    body = padded([[{"text": f"Le suivi des prêts chez {named} m'intéresse.", "facts": ["F1"]}],
            [{"text": ANSWER, "facts": ["F3"]}],
            [{"text": "Parlons-en.", "facts": ["F1"]}]])  # fmt: skip
    verdicts = _result({"verdicts": [{"supported": True, "reason": None}] * 3})
    runner = AgentRunner(
        FakeBackend([_result({"answers": {}, "formal": False, "cover_letter": body}), verdicts])
    )

    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)

    with Session(engine) as session:
        assert session.scalars(select(DraftAnswer.judge_issues)).one() == issues
    if issues:
        assert _stopped_at(data_dir, engine, application_id, "drafted") == "judge_warning"
    else:
        assert _moves(engine, application_id)[-1] == ("drafted", "answers_checked", "fast_apply")


def test_a_cv_photo_not_decided_stops_fast_apply_at_the_answers_gate(
    cv_dir: tuple[Path, Engine],
):
    directory, engine = cv_dir

    application_id = _drafted(engine, directory, DRAFTED, SUPPORTED, _tailored(photo="unknown"))

    assert _stopped_at(directory, engine, application_id, "drafted") == "cv_photo"


def test_a_supervision_handed_over_stops_fast_apply_at_the_answers_gate(
    data_dir: Path, engine: Engine
):
    application_id = _fast_applying(engine, "form_captured", form_fields=FIELDS)
    with Session(engine) as session, session.begin():
        session.add(Supervision(user_id=1, application_id=application_id, stage="filling",
                                action="handed_over", error="fill_not_loaded", step=None,
                                reason="Le site ne charge pas.", target=None, at=NOON))  # fmt: skip
    runner = AgentRunner(FakeBackend([DRAFTED, SUPPORTED]))
    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)

    assert _stopped_at(data_dir, engine, application_id, "drafted") == "handed_over"


@pytest.mark.parametrize(
    ("problems", "values", "code"),
    [
        ([{"severity": "warning", "field": "Ville", "message": "Lyon ?"}], {}, "review_problem"),
        ([], {"filled_fields": [*FILLED[:4], {"field": 4, "value": ""}, *FILLED[5:]]},
         "required_empty"),
        ([], {"form_fields": [*FIELDS, REMOTE], "filled_fields": [*FILLED, SHOWN_DEFAULT],
              "fill_choices": [LEFT_BLANK]}, "required_empty"),  # the page's default is no pick
        ([], {"cv_warning": "cv_no_photo"}, "cv_warning"),
        ([], {"fill_error": "fill_lock_failed"}, "stage_error"),
    ],
)  # fmt: skip
def test_a_form_not_clean_stops_fast_apply_at_the_form_gate(
    data_dir: Path, engine: Engine, problems: list[dict[str, str]], values: dict[str, Any],
    code: str,
):  # fmt: skip
    application_id = _reviewed(engine, data_dir, *problems, **values)

    assert _stopped_at(data_dir, engine, application_id, "reviewed") == code


def test_fast_apply_turned_off_while_the_form_gate_runs_authorizes_no_send(
    data_dir: Path, engine: Engine
):
    stored = {"form_fields": FIELDS, "filled_fields": FILLED, "fill_plan": PLAN}
    application_id = _fast_applying(engine, "reviewed", review_problems=[], **stored)

    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)  # read before the turn-off
        with _client(data_dir) as client:
            turned_off = client.delete(f"/api/applications/{application_id}/fast-apply")
        assert turned_off.status_code == 204
        pass_form_gate(session, application, load_profile(data_dir), NOON.replace(tzinfo=None))

    application = _get(engine, application_id)
    assert (application.state, application.send_authorized_at) == ("reviewed", None)
    assert application.fast_apply_at is None
    assert _moves(engine, application_id) == []


def test_gates_passed_by_fast_apply_are_its_state_changes_and_record_no_label(
    cv_dir: tuple[Path, Engine],
):
    directory, engine = cv_dir
    tailored = _tailored(_change("reorder", BULLETS, order=[2, 0, 1]), photo="without")

    drafted = _drafted(engine, directory, DRAFTED, SUPPORTED, tailored)
    reviewed = _reviewed(engine, directory, cv_photo="without")

    assert _moves(engine, drafted)[:2] == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "fast_apply"),
    ]  # fmt: skip
    assert _moves(engine, reviewed) == [
        ("filled", "reviewed", "review"), ("reviewed", "form_checked", "fast_apply"),
        ("form_checked", "validated", "fast_apply"),
    ]  # fmt: skip
    assert _get(engine, reviewed).send_authorized_at == NOON.replace(tzinfo=None)  # app clock
    with Session(engine) as session:
        assert session.scalars(select(DraftAnswer.status)).all() == ["accepted"]
        assert session.scalars(select(CvChange.status)).all() == ["accepted"]
        assert session.scalars(select(Label)).all() == []


def test_a_later_pages_answers_gate_is_passed_as_the_first(data_dir: Path, engine: Engine):
    paged = [*({**field, "page": 1} for field in IDENTITY), {**QUESTION, "page": 2}]
    application_id = _fast_applying(engine, "form_captured", form_fields=paged)
    offer_id = _get(engine, application_id).offer_id
    with Session(engine) as session, session.begin():  # its page 2 asks what the gate did not
        session.add(StateChange(user_id=1, offer_id=offer_id, application_id=application_id,
                                from_state="answers_checked", to_state="form_captured",
                                actor="form_capture"))  # fmt: skip
    runner = AgentRunner(FakeBackend([DRAFTED, SUPPORTED]))
    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)

    assert _moves(engine, application_id)[1:3] == [
        ("form_captured", "drafted", "drafting"), ("drafted", "answers_checked", "fast_apply"),
    ]  # fmt: skip


def test_a_failed_send_of_a_fast_apply_application_is_kept_and_never_sent_again(
    data_dir: Path, engine: Engine
):
    application_id = _reviewed(engine, data_dir)
    assert _get(engine, application_id).send_authorized_at is not None

    with _client(data_dir) as client:
        failed = client.post(f"/api/browser/sends/{application_id}/failure",
                             json={"reason": "captcha"}, headers=EXTENSION)  # fmt: skip
        assert failed.status_code == 204
        assert client.get("/api/browser/sends", headers=EXTENSION).json() == []
        again = client.post(f"/api/browser/sends/{application_id}", headers=EXTENSION)
        review = client.get(f"/api/applications/{application_id}/review").json()

    assert again.status_code == 409
    assert (review["state"], review["send_authorized"], review["send_error"]) == (
        "validated", False, "send_captcha",
    )  # fmt: skip


def test_a_sent_fast_apply_application_shows_in_sent_and_is_written_back_to_notion(
    data_dir: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr("applai.watch.notion.NOTION_API", notion.url)
    monkeypatch.setenv("APPLAI_NOTION_TOKEN", TOKEN)
    (data_dir / "notion.yaml").write_text(NOTION_YAML)
    notion.rows = []
    written, failing = _reviewed(engine, data_dir), _reviewed(engine, data_dir)

    with _client(data_dir) as client:
        assert client.post(f"/api/browser/sends/{written}", headers=EXTENSION).status_code == 204
        [page] = [body for path, _, body in notion.requests if path == "/v1/pages"]
        notion.write_answer = (503, {"object": "error", "message": "indisponible"})
        assert client.post(f"/api/browser/sends/{failing}", headers=EXTENSION).status_code == 204
        row = next(r for r in client.get("/api/services").json()["applai"] if r["id"] == "notion")
        assert row["state"] == "red"
        before = len(notion.requests)
        assert client.post(f"/api/browser/sends/{failing}", headers=EXTENSION).status_code == 409
        assert len(notion.requests) == before
        sent = client.get("/api/applications").json()["sent"]
        review = client.get(f"/api/applications/{written}/review").json()

    with Session(engine) as session:
        url = session.get_one(Offer, _get(engine, written).offer_id).url
    assert page["properties"]["Lien"] == {"url": url}
    assert {row["id"] for row in sent} == {written, failing}
    assert all(row["fast_apply_at"] == "2026-11-20T09:00:00Z" for row in sent)
    assert review["state"] == "sent"


@pytest.mark.parametrize("ask", ["fill_again", "signed_in"])
def test_a_fill_again_ends_fast_apply_and_the_send_is_the_candidates_again(
    data_dir: Path, engine: Engine, ask: str
):
    application_id = _reviewed(engine, data_dir)  # validated, its send queued
    with _client(data_dir) as client:
        if ask == "fill_again":
            asked = client.post(f"/api/applications/{application_id}/fill-again")
        else:
            with engine.begin() as connection:  # its tab, kept at a sign-in page, now shows none
                connection.execute(
                    update(Application).values(fill_error="fill_again_sign_in_needed")
                )
            asked = client.post(f"/api/browser/signed-in/{application_id}", headers=EXTENSION)
        assert asked.status_code == 204
        filled_in_chrome(engine, data_dir, application_id, FILLED, CLEAN)

    assert _stopped_at(data_dir, engine, application_id, "reviewed") == "fill_again"
