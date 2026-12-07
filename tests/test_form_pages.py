"""A form spread over several pages at one URL, already stored with each field's page: the
extension fills it page by page, code plans the pages it fills alone, and a later page that asks
open questions has its own answers gate. Real SQLite, migrations and app; the models are mocked."""

import base64
import json
import shutil
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx2
import pytest
from demo_profile import DEMO_DIR, profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.drafting import draft_application
from applai.drafting_judge import JUDGE
from applai.filling import by_code
from applai.models import AgentRun, Application, DraftAnswer, Label, Offer, Scan
from applai.orchestrator import Actor, ApplicationState, move
from applai.profile import load_profile
from applai.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
LEVER = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer/apply"
WHY = "Pourquoi Pivoine Analytics ?"


def _field(label: str, kind: str) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": []}


PAGE_1 = [_field("Prénom", "text"), _field("Nom", "text"), _field("E-mail", "email"),
          _field("Téléphone", "phone")]  # fmt: skip
PAGE_2 = [_field("Ville", "text"), _field("Profil LinkedIn", "text")]  # identity only
PAGE_2_ASKS = [_field("Ville", "text"), _field(WHY, "textarea")]  # an open question: field 5
PLAN_1 = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"},
          {"field": 1, "label": "Nom", "kind": "fill", "value": "Dupont"},
          {"field": 2, "label": "E-mail", "kind": "fill", "value": "jeanne.dupont@example.org"},
          {"field": 3, "label": "Téléphone", "kind": "fill",
           "value": "+33 6 00 00 00 00"}]  # fmt: skip
CITY = {"label": "Ville", "kind": "fill", "value": "Lyon"}
JUDGED = AgentResult(output={"verdicts": [{"supported": True, "reason": None}]},
                     usage=Usage(model="claude-haiku-5-5"))  # fmt: skip


def _captured(fields: list[dict[str, Any]]) -> dict[str, list[Any]]:
    """What a fill serves of a page's fields as captured: none is in a section."""
    return {"labels": [field["label"] for field in fields], "sections": [None] * len(fields)}


def _paged(fields: list[dict[str, Any]], page: int) -> list[dict[str, Any]]:
    return [{**field, "page": page} for field in fields]


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    (tmp_path / "profile.yaml").write_text(profile_without_cv_sources(), encoding="utf-8")
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        done = datetime(2026, 11, 20, 7, 31)  # today's scan is done: none at startup
        session.add(Scan(user_id=1, by_hand=False, started_at=done, finished_at=done, errors=[]))
    yield engine
    engine.dispose()


@contextmanager
def _client(
    data_dir: Path, *results: AgentResult | Exception
) -> Generator[tuple[TestClient, FakeBackend]]:
    """The real app with the watch on and the model mocked."""
    model = FakeBackend(results)
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(404)))
    watch = Watch(http=http, runner=AgentRunner(model), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client, model


def _application(engine: Engine, state: str = "created", **more: Any) -> int:
    """An application of the fictional Pivoine Analytics with its form's URL: its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=LEVER,
                                  **more)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _store(engine: Engine, data_dir: Path, application_id: int, fields: list[dict[str, Any]],
           page: int) -> None:  # fmt: skip
    """A page of identity fields stored after the pages before it, planned by code, as a form
    captured page by page was: the application is form_captured."""
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        before = application.form_fields or []
        actions, _ = by_code(fields, {}, load_profile(data_dir), cv=False)
        planned = [
            {**action.model_dump(), "field": action.field + len(before)} for action in actions
        ]
        application.form_fields = [*before, *_paged(fields, page)]
        application.fill_plan = [*(application.fill_plan or []), *planned]
        if application.state == ApplicationState.CREATED:
            move(session, application, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)


def _fills(client: TestClient) -> list[dict[str, Any]]:
    return client.get("/api/browser/fills", headers=EXTENSION).json()


def test_an_answers_checked_paged_form_is_served_its_last_page(data_dir: Path, engine: Engine):
    plan = [
        *PLAN_1,
        {"field": 4, **CITY},
        {"field": 5, "label": WHY, "kind": "fill", "value": "J'ai construit une prévision."},
    ]
    fields = [*_paged(PAGE_1, 1), *_paged(PAGE_2_ASKS, 2)]
    application_id = _application(engine, "answers_checked", form_fields=fields, fill_plan=plan)

    with _client(data_dir) as (client, _):
        fills = _fills(client)

    page_2 = [{"field": 0, **CITY}, {**plan[5], "field": 1}]  # counted from the page's first field
    assert fills == [{"application_id": application_id, "url": LEVER, "page": 2,
                      "actions": page_2, **_captured(PAGE_2_ASKS)}]  # fmt: skip


def test_a_stored_pages_error_clears_at_the_answers_gate(data_dir: Path, engine: Engine):
    # Page 1 read again failed at form_captured; past it, page 1 can no longer be posted.
    fields = [*_paged(PAGE_1, 1), *_paged(PAGE_2, 2)]
    application_id = _application(engine, "drafted", form_fields=fields,
                                  form_url_error="form_not_read", form_failed_page=1)  # fmt: skip

    with _client(data_dir) as (client, _):
        checked = client.post(f"/api/applications/{application_id}/answers-checked")
        again = client.post(f"/api/applications/{application_id}/answers-checked")
        [row] = client.get("/api/applications").json()["in_progress"]

    assert (checked.status_code, again.status_code) == (204, 409)
    assert (row["state"], row["form_url_error"]) == ("answers_checked", None)
    assert _get(engine, application_id).form_fields == fields


# A form turned page by page by the extension (#285): it reports each page it filled, and the
# page it stops on, which shows a send button or is a review page, is the final page.
CITY_ONLY = [_field("Ville", "text")]
CONFIRM = [_field("Confirmez votre e-mail", "email")]
SHOT = base64.b64encode(b"\x89PNG\r\n\x1a\n").decode()  # a PNG's signature, as ApplAI checks it
NO_PROBLEM = AgentResult(output={"problems": []}, usage=Usage(model="claude-sonnet-5-5"))


def _report(client: TestClient, application_id: int, page: int, **more: Any) -> int:
    """The extension's report of a page it filled: each served action's field, filled."""
    [fill] = [fill for fill in _fills(client) if fill["application_id"] == application_id]
    fields = [{"field": action["field"], "value": action["value"]} for action in fill["actions"]]
    body = {"fields": fields, "page": page, **more}
    return client.post(f"/api/browser/fills/{application_id}", json=body,
                       headers=EXTENSION).status_code  # fmt: skip


def test_a_3_page_form_with_no_open_question_is_filled_page_by_page_then_reviewed(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine)

    with _client(data_dir, NO_PROBLEM) as (client, model):
        _store(engine, data_dir, application_id, PAGE_1, 1)
        turned = [_report(client, application_id, 1)]
        after_1 = _fills(client)
        repeated = client.post(f"/api/browser/fills/{application_id}",
                               json={"fields": [], "page": 1}, headers=EXTENSION)  # fmt: skip
        _store(engine, data_dir, application_id, CITY_ONLY, 2)
        turned.append(_report(client, application_id, 2))
        _store(engine, data_dir, application_id, CONFIRM, 3)
        final = _report(client, application_id, 3, final=True, screenshot=SHOT)
        drafted = (_get(engine, application_id).state, _fills(client))
        gate = client.post(f"/api/applications/{application_id}/answers-checked")
        again = [fill["page"] for fill in _fills(client)]
        filled = _report(client, application_id, 3, final=True, screenshot=SHOT)

    assert (turned, final, gate.status_code, filled) == ([204, 204], 204, 204, 204)
    assert after_1 == []  # page 1 is not filled twice
    assert repeated.status_code == 409
    assert drafted == ("drafted", [])  # no open question: drafted at once, filled after the gate
    assert again == [3]  # the final page, in the tab left open
    application = _get(engine, application_id)
    assert application.state == "reviewed"
    assert [spec.name for spec in model.specs] == ["review"]
    every = range(len(PAGE_1) + len(CITY_ONLY) + len(CONFIRM))
    filled_fields = application.filled_fields or []
    assert [entry["field"] for entry in filled_fields] == list(every)
    assert all(entry["value"] for entry in filled_fields)


def test_the_final_page_without_a_screenshot_is_refused_and_filled_once_after_a_retry(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine)

    with _client(data_dir, NO_PROBLEM) as (client, model):
        _store(engine, data_dir, application_id, PAGE_1, 1)
        _report(client, application_id, 1)
        _store(engine, data_dir, application_id, CITY_ONLY, 2)
        _report(client, application_id, 2)
        _store(engine, data_dir, application_id, CONFIRM, 3)
        _report(client, application_id, 3, final=True, screenshot=SHOT)
        client.post(f"/api/applications/{application_id}/answers-checked")
        refused = _report(client, application_id, 3, final=True)  # no screenshot
        [row] = client.get("/api/applications").json()["in_progress"]
        held = _fills(client)
        state = _get(engine, application_id).state
        with Session(engine) as session, session.begin():  # the next scan starts
            later = datetime(2026, 11, 20, 13, 0)
            session.add(Scan(user_id=1, by_hand=False, started_at=later, errors=[]))
        filled = _report(client, application_id, 3, final=True, screenshot=SHOT)
        body: dict[str, object] = {"fields": [], "page": 3, "final": True, "screenshot": SHOT}
        again = client.post(f"/api/browser/fills/{application_id}", json=body, headers=EXTENSION)

    assert (refused, held, state) == (422, [], "answers_checked")
    assert row["fill_error"] == "fill_no_screenshot"
    assert (filled, again.status_code) == (204, 409)
    assert [spec.name for spec in model.specs] == ["review"]  # reviewed once, after the screenshot
    assert _get(engine, application_id).state == "reviewed"


def test_a_failed_page_turn_keeps_the_state_and_is_served_again_after_the_next_scan(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine)
    failure = f"/api/browser/fills/{application_id}/failure"

    with _client(data_dir) as (client, _):
        _store(engine, data_dir, application_id, PAGE_1, 1)
        failed = client.post(failure, json={"reason": "not_turned"}, headers=EXTENSION)
        [row] = client.get("/api/applications").json()["in_progress"]
        held = _fills(client)
        with Session(engine) as session, session.begin():  # the next scan starts
            later = datetime(2026, 11, 20, 13, 0)
            session.add(Scan(user_id=1, by_hand=False, started_at=later, errors=[]))
        retried = [fill["page"] for fill in _fills(client)]

    assert failed.status_code == 204
    assert (row["state"], row["fill_error"]) == ("form_captured", "fill_not_turned")
    assert held == []  # nothing is filled again before the next scan
    assert retried == [1]
    application = _get(engine, application_id)
    assert (application.state, application.filled_fields) == ("form_captured", None)


# A form whose pages 2 and 3 both ask open questions (#291): each page has its own answers gate.
PROJECT = "Votre projet le plus marquant ?"
PROJECT_TEXT = "J'ai construit la prévision des délais de livraison."


def _accept_all(client: TestClient, application_id: int) -> list[int]:
    """Accept every answer the gate lists, then close it: the fields of the answers listed."""
    answers = client.get(f"/api/applications/{application_id}/draft").json()["answers"]
    for answer in answers:
        client.post(f"/api/applications/{application_id}/draft/{answer['id']}",
                    json={"decision": "accept"})  # fmt: skip
    assert client.post(f"/api/applications/{application_id}/answers-checked").status_code == 204
    return [answer["field_index"] for answer in answers]


def _labels(engine: Engine) -> list[tuple[int | None, str, bool]]:
    with Session(engine) as session:
        labels = session.scalars(select(Label).order_by(Label.id))
        return [(label.answer_id, label.decision, label.correction) for label in labels]


def _statuses(engine: Engine, application_id: int) -> dict[int, str]:
    with Session(engine) as session:
        query = select(DraftAnswer).where(DraftAnswer.application_id == application_id)
        return {answer.field_index: answer.status for answer in session.scalars(query)}


LETTER = "Lettre de motivation"
THREE_PAGES = [*_paged(PAGE_1, 1), *_paged([_field(LETTER, "textarea")], 2),
               *_paged([_field(PROJECT, "textarea")], 3)]  # fmt: skip


def _reopened(engine: Engine, state: str) -> tuple[int, int]:
    """An application past page 2's gate, its letter accepted and its CV tailored, moved back
    to form_captured by page 3, then put in state: its id, its letter's."""
    application_id = _application(engine, "answers_checked", form_fields=THREE_PAGES,
                                  cv_headline="Data engineer", cv_photo="with")  # fmt: skip
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        move(session, application, ApplicationState.FORM_CAPTURED, Actor.FORM_CAPTURE)
        run = AgentRun(user_id=1, offer_id=application.offer_id, application_id=application_id,
                       agent="drafting", model="claude-opus-5-5", started_at=NOON,
                       duration_ms=1, input_tokens=1, output_tokens=1, outcome="ok")  # fmt: skip
        session.add(run)
        session.flush()
        letter = DraftAnswer(user_id=1, application_id=application_id, agent_run_id=run.id,
                             kind="cover_letter", field_index=4, label=LETTER, sentences=[],
                             text="Madame, Monsieur,", status="accepted")  # fmt: skip
        session.add(letter)
        if state == "drafted":
            session.add(DraftAnswer(user_id=1, application_id=application_id,
                                    agent_run_id=run.id, kind="question", field_index=5,
                                    label=PROJECT, sentences=[], text=PROJECT_TEXT))  # fmt: skip
            move(session, application, ApplicationState.DRAFTED, Actor.DRAFTING)
        session.flush()
        return application_id, letter.id


def test_a_later_pages_drafting_reads_that_page_alone_and_does_not_tailor_the_cv_again(
    tmp_path: Path,
):
    shutil.copytree(DEMO_DIR, tmp_path / "demo")  # with its CV sources
    demo = tmp_path / "demo"
    engine = open_database(demo)
    drafted = AgentResult(output={"answers": {"5": [{"text": PROJECT_TEXT, "facts": ["F3"]}]}},
                          usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    model = FakeBackend([drafted, JUDGED])
    try:
        application_id, _ = _reopened(engine, "form_captured")
        draft_application(AgentRunner(model), engine, application_id, load_profile(demo), demo)
        application = _get(engine, application_id)
    finally:
        engine.dispose()

    assert [spec.name for spec in model.specs] == ["drafting", JUDGE]
    sent = json.loads(model.specs[0].input)
    assert (sent["questions"], "cover_letter" in sent) == ([{"field": 5, "label": PROJECT}], False)
    assert (application.state, application.cv_headline, application.cv_photo) == (
        "drafted", "Data engineer", "with",
    )  # fmt: skip


def test_a_later_gate_refuses_decisions_on_earlier_answers_and_on_the_cv(
    data_dir: Path, engine: Engine
):
    application_id, letter_id = _reopened(engine, "drafted")
    path = f"/api/applications/{application_id}"

    with _client(data_dir) as (client, model):
        draft = client.get(f"{path}/draft").json()
        refused = [
            client.post(f"{path}/draft/{letter_id}", json={"decision": "edit", "text": "Autre."}),
            client.post(f"{path}/draft/{letter_id}/short"),
            client.post(f"{path}/cv/photo", json={"photo": "without"}),
            client.post(f"{path}/cv/headline", json={"text": "Analytics engineer"}),
        ]
        _accept_all(client, application_id)

    assert [answer["field_index"] for answer in draft["answers"]] == [5]
    assert (draft["cv_photo"], draft["cv_changes"]) == (None, [])  # the CV was checked before
    assert [response.status_code for response in refused] == [409, 409, 409, 409]
    assert model.specs == []
    assert _statuses(engine, application_id) == {4: "accepted", 5: "accepted"}
    assert len(_labels(engine)) == 1  # page 3's answer only
    application = _get(engine, application_id)
    assert (application.state, application.cv_photo, application.cv_headline) == (
        "answers_checked", "with", "Data engineer",
    )  # fmt: skip
