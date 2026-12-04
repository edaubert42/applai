"""What the candidate changes in the filled tab before an authorized send is recorded as
corrections at the send (applai.browser.send_done), and given to Drafting as edits."""

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.drafting import DRAFTING_MODEL, draft_application
from applai.drafting_judge import JUDGE_MODEL
from applai.models import Application, Offer, SendCorrection
from applai.profile import load_profile

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://jobs.example.org/brightlake/1/apply"
FIELDS: list[dict[str, Any]] = [
    {"label": "Nom et prénom", "type": "text", "required": True, "options": []},
    {"label": "Ville", "type": "text", "required": True, "options": []},
    {"label": "CV", "type": "file", "required": True, "options": []},
    {"label": "Pays", "type": "select", "required": False, "options": ["France", "Belgique"]},
]
FILLED = [
    {"field": 0, "value": "Camille Martin"},
    {"field": 1, "value": "Lyon"},
    {"field": 2, "file": "CV_Camille_Martin.pdf"},
    {"field": 3, "unfilled": "option_missing"},
]
AS_FILLED = [
    {"label": "Nom et prénom", "value": "Camille Martin"},
    {"label": "Ville", "value": "Lyon"},
    {"label": "CV", "value": "", "file": "CV_Camille_Martin.pdf"},
    {"label": "Pays", "value": "France"},
]


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    eng = open_database(data_dir)
    yield eng
    eng.dispose()


@pytest.fixture
def client(data_dir: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(data_dir, frontend_dir=data_dir / "none")
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def _authorized(engine: Engine, client: TestClient) -> int:
    """Camille Martin's application to Brightlake, filled and reviewed, then validated and
    authorized to send with « Tout est bon, envoyer »."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/brightlake/{uuid4()}",
                      title="Data engineer", company="Brightlake", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        app = Application(user_id=1, offer_id=offer.id, state="reviewed", form_url=FORM,
                          form_fields=FIELDS, filled_fields=FILLED, review_problems=[])  # fmt: skip
        session.add(app)
        session.flush()
        application_id = app.id
    url = f"/api/applications/{application_id}/validate-and-authorize"
    assert client.post(url, json={"state": "reviewed"}).status_code == 204
    return application_id


def _sent(client: TestClient, application_id: int, body: dict[str, Any] | None) -> int:
    url = f"/api/browser/sends/{application_id}"
    return client.post(url, json=body, headers=EXTENSION).status_code


def _review(client: TestClient, application_id: int) -> dict[str, Any]:
    return client.get(f"/api/applications/{application_id}/review").json()


def _read(**changed: dict[str, Any]) -> dict[str, Any]:
    """The send report of a tab showing the form as filled, but the fields changed."""
    return {"fields": [changed.get(f["label"], f) for f in AS_FILLED]}


def test_a_city_typed_in_the_tab_before_the_send_is_a_correction_of_that_field(
    engine: Engine, client: TestClient
):
    application_id = _authorized(engine, client)

    assert _sent(client, application_id, _read(Ville={"label": "Ville", "value": "Lyon 3e"})) == 204

    review = _review(client, application_id)
    assert review["state"] == "sent"
    assert review["send_corrections"] == [{"label": "Ville", "filled": "Lyon", "sent": "Lyon 3e"}]
    assert review["send_read_error"] is None


def test_a_field_as_filled_records_nothing_a_file_only_its_name_and_a_field_not_found_not_read(
    engine: Engine, client: TestClient
):
    application_id = _authorized(engine, client)
    same_file = {"label": "CV", "value": "C:\\fakepath\\x.pdf", "file": "CV_Camille_Martin.pdf"}
    read = _read(CV=same_file)
    read["fields"] = [f for f in read["fields"] if f["label"] != "Nom et prénom"]

    assert _sent(client, application_id, read) == 204
    assert _review(client, application_id)["send_corrections"] == [
        {"label": "Nom et prénom", "filled": "Camille Martin", "sent": None},  # not read
    ]

    other = _authorized(engine, client)
    renamed = {"label": "CV", "value": "", "file": "CV_Camille_Martin_EN.pdf"}
    assert _sent(client, other, _read(CV=renamed)) == 204
    assert _review(client, other)["send_corrections"] == [
        {"label": "CV", "filled": "CV_Camille_Martin.pdf", "sent": "CV_Camille_Martin_EN.pdf"},
    ]


def test_a_send_whose_read_failed_is_recorded_sent_and_shows_the_corrections_were_not_read(
    engine: Engine, client: TestClient
):
    application_id = _authorized(engine, client)

    assert _sent(client, application_id, {}) == 204

    review = _review(client, application_id)
    assert (review["state"], review["send_corrections"]) == ("sent", [])
    assert review["send_read_error"] == "send_not_read"


def test_a_failed_send_records_no_correction_and_a_report_posted_again_records_each_once(
    engine: Engine, client: TestClient
):
    failed = _authorized(engine, client)
    url = f"/api/browser/sends/{failed}/failure"
    assert client.post(url, json={"reason": "captcha"}, headers=EXTENSION).status_code == 204
    assert _sent(client, failed, _read(Ville={"label": "Ville", "value": "Lyon 3e"})) == 409
    assert _review(client, failed)["state"] == "validated"

    sent = _authorized(engine, client)
    report = _read(Ville={"label": "Ville", "value": "Lyon 3e"})
    assert _sent(client, sent, report) == 204
    assert _sent(client, sent, report) == 409  # the extension posts it again: nothing more

    with Session(engine) as session:
        rows = session.scalars(select(SendCorrection)).all()
        assert [(row.application_id, row.label) for row in rows] == [(sent, "Ville")]


def test_a_read_too_long_to_keep_still_records_the_send_with_the_corrections_not_read(
    engine: Engine, client: TestClient
):
    application_id = _authorized(engine, client)
    too_long = {"label": "Ville", "value": "x" * 20_001}

    assert _sent(client, application_id, _read(Ville=too_long)) == 204

    review = _review(client, application_id)
    assert (review["state"], review["send_corrections"]) == ("sent", [])
    assert review["send_read_error"] == "send_not_read"


def _drafting_input(engine: Engine) -> tuple[int, int, dict[str, Any]]:
    """A next application with one question, drafted: its id, its answer's, Drafting's input."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/{uuid4()}", title="Data engineer",
                      company="Pivoine Analytics", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        field: dict[str, Any] = {"label": "Poste actuel", "type": "textarea", "required": True,
                                 "options": []}  # fmt: skip
        app = Application(user_id=1, offer_id=offer.id, state="form_captured", form_fields=[field])
        session.add(app)
        session.flush()
        application_id = app.id
    drafted = {"answers": {"0": [{"text": "Data Engineer", "facts": ["F1"]}]}}
    verdicts = {"verdicts": [{"supported": True, "reason": None}]}
    backend = FakeBackend([
        AgentResult(output=drafted, usage=Usage(model=DRAFTING_MODEL)),
        AgentResult(output=verdicts, usage=Usage(model=JUDGE_MODEL)),
    ])  # fmt: skip
    [answer] = draft_application(AgentRunner(backend), engine, application_id,
                                 load_profile(DEMO_DIR))  # fmt: skip
    spec = next(spec for spec in backend.specs if spec.name == "drafting")
    return application_id, answer.id, json.loads(spec.input)


def test_corrections_at_the_send_reach_drafting_as_edits_newest_first_and_not_read_does_not(
    engine: Engine, client: TestClient
):
    drafted, answer, _ = _drafting_input(engine)
    url = f"/api/applications/{drafted}/draft/{answer}"
    assert client.post(url, json={"decision": "edit", "text": "Ingénieure"}).status_code == 200
    first, second = _authorized(engine, client), _authorized(engine, client)
    assert _sent(client, first, _read(Ville={"label": "Ville", "value": "Lyon 3e"})) == 204
    read = _read(Ville={"label": "Ville", "value": "Villeurbanne"})
    read["fields"] = read["fields"][1:]  # « Nom et prénom » not read
    assert _sent(client, second, read) == 204

    assert _drafting_input(engine)[2]["edits"] == [
        {"label": "Ville", "before": "Lyon", "after": "Villeurbanne"},
        {"label": "Ville", "before": "Lyon", "after": "Lyon 3e"},
        {"label": "Poste actuel", "before": "Data Engineer", "after": "Ingénieure"},
    ]
