"""What the candidate changes in the filled tab before an authorized send is recorded as
corrections at the send (applai.api.browser.send_done), and given to Drafting as edits."""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.models import Application, Offer
from applai.profile import load_profile
from applai.texts.draft.agent import DRAFTING_MODEL
from applai.texts.draft.judge import JUDGE_MODEL
from applai.texts.drafting import draft_application

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FIELDS: list[dict[str, Any]] = [
    {"label": label, "type": kind, "required": True, "options": []}
    for label, kind in [("Nom et prénom", "text"), ("Ville", "text"), ("CV", "file"),
                        ("Pays", "select"), ("Poste actuel", "textarea")]
]  # fmt: skip
FILLED = [{"field": 0, "value": "Camille Martin"}, {"field": 1, "value": "Lyon"},
          {"field": 2, "file": "CV_Camille_Martin.pdf"},
          {"field": 3, "unfilled": "option_missing"}]  # fmt: skip
AS_FILLED = [{"label": "Nom et prénom", "value": "Camille Martin"},
             {"label": "Ville", "value": "Lyon"},
             {"label": "CV", "value": "", "file": "CV_Camille_Martin.pdf"},
             {"label": "Pays", "value": "France"}]  # fmt: skip
CITY = {"label": "Ville", "value": "Lyon 3e"}


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


def _application(engine: Engine, state: str, **more: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/brightlake/{uuid4()}",
                      title="Data engineer", company="Brightlake", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        app = Application(user_id=1, offer_id=offer.id, state=state, **more)
        session.add(app)
        session.flush()
        return app.id


def _authorized(engine: Engine, client: TestClient, filled: list[dict[str, Any]] = FILLED) -> int:
    """Camille Martin's application to Brightlake, filled and reviewed, then validated and
    authorized to send with « Tout est bon, envoyer »."""
    application_id = _application(engine, "reviewed", form_fields=FIELDS, filled_fields=filled,
                                  review_problems=[], form_url="https://example.org/1")  # fmt: skip
    url = f"/api/applications/{application_id}/validate-and-authorize"
    assert client.post(url, json={"state": "reviewed"}).status_code == 204
    return application_id


def _sent(client: TestClient, application_id: int, body: dict[str, Any]) -> int:
    url = f"/api/browser/sends/{application_id}"
    return client.post(url, json=body, headers=EXTENSION).status_code


def _review(client: TestClient, application_id: int) -> dict[str, Any]:
    return client.get(f"/api/applications/{application_id}/review").json()


def _read(missing: str = "", **changed: dict[str, Any]) -> dict[str, Any]:
    """The send report of a tab showing the form as filled, but fields changed or missing."""
    return {"fields": [changed.get(f["label"], f) for f in AS_FILLED if f["label"] != missing]}


def test_a_city_typed_in_the_tab_before_the_send_is_a_correction_of_that_field(
    engine: Engine, client: TestClient
):
    application_id = _authorized(engine, client)

    assert _sent(client, application_id, _read(Ville=CITY)) == 204

    review = _review(client, application_id)
    assert (review["state"], review["send_read_error"]) == ("sent", None)
    assert review["send_corrections"] == [{"label": "Ville", "filled": "Lyon", "sent": "Lyon 3e"}]


def test_a_field_as_filled_records_nothing_a_file_only_its_name_and_a_field_not_found_not_read(
    engine: Engine, client: TestClient
):
    same, other = _authorized(engine, client), _authorized(engine, client)
    same_file = {"label": "CV", "value": "C:\\fakepath\\x.pdf", "file": "CV_Camille_Martin.pdf"}
    renamed = {"label": "CV", "value": "", "file": "CV_Camille_Martin_EN.pdf"}

    assert _sent(client, same, _read("Nom et prénom", CV=same_file)) == 204
    assert _sent(client, other, _read(CV=renamed)) == 204

    not_read = {"label": "Nom et prénom", "filled": "Camille Martin", "sent": None}
    assert _review(client, same)["send_corrections"] == [not_read]
    new_cv = {"label": "CV", "filled": "CV_Camille_Martin.pdf", "sent": "CV_Camille_Martin_EN.pdf"}
    assert _review(client, other)["send_corrections"] == [new_cv]


def test_a_send_whose_read_failed_or_cannot_be_kept_is_sent_and_shows_it_was_not_read(
    engine: Engine, client: TestClient
):
    for report in ({}, _read(Ville={"label": "Ville", "value": "x" * 20_001})):
        application_id = _authorized(engine, client)
        assert _sent(client, application_id, report) == 204
        review = _review(client, application_id)
        assert (review["state"], review["send_corrections"]) == ("sent", [])
        assert review["send_read_error"] == "send_not_read"


def test_a_send_whose_read_lists_no_field_is_sent_not_read_and_posted_again_adds_no_correction(
    engine: Engine, client: TestClient
):
    application_id = _authorized(engine, client)

    assert _sent(client, application_id, {"fields": []}) == 204
    assert _sent(client, application_id, {"fields": []}) == 409  # the extension posts it again

    review = _review(client, application_id)
    assert (review["state"], review["send_read_error"], review["send_corrections"]) == (
        "sent",
        "send_not_read",
        [],
    )


def test_a_field_the_candidate_emptied_in_a_read_that_lists_the_fields_is_its_only_correction(
    engine: Engine, client: TestClient
):
    application_id = _authorized(engine, client)

    assert _sent(client, application_id, _read(Ville={"label": "Ville", "value": ""})) == 204

    review = _review(client, application_id)
    assert (review["state"], review["send_read_error"]) == ("sent", None)
    assert review["send_corrections"] == [{"label": "Ville", "filled": "Lyon", "sent": ""}]


def test_a_read_that_lists_no_field_of_a_form_with_no_filled_value_misses_nothing(
    engine: Engine, client: TestClient
):
    blank = [{"field": 1, "value": ""}, {"field": 3, "unfilled": "option_missing"}]
    application_id = _authorized(engine, client, blank)

    assert _sent(client, application_id, {"fields": []}) == 204

    review = _review(client, application_id)
    assert (review["state"], review["send_read_error"], review["send_corrections"]) == (
        "sent",
        None,
        [],
    )


def test_a_failed_send_records_no_correction_and_a_report_posted_again_records_each_once(
    engine: Engine, client: TestClient
):
    failed, sent = _authorized(engine, client), _authorized(engine, client)
    url = f"/api/browser/sends/{failed}/failure"
    assert client.post(url, json={"reason": "captcha"}, headers=EXTENSION).status_code == 204
    assert _sent(client, failed, _read(Ville=CITY)) == 409

    assert _sent(client, sent, _read(Ville=CITY)) == 204
    assert _sent(client, sent, _read(Ville=CITY)) == 409  # the extension posts it again

    unsent = _review(client, failed)
    assert (unsent["state"], unsent["send_corrections"]) == ("validated", [])
    assert len(_review(client, sent)["send_corrections"]) == 1


def _drafted(engine: Engine) -> tuple[int, int, dict[str, Any]]:
    """A next application asking « Poste actuel », drafted: its id, its answer's, the input."""
    application_id = _application(engine, "form_captured", form_fields=FIELDS[4:])
    backend = FakeBackend([
        AgentResult(output={"answers": {"0": [{"text": "Data Engineer", "facts": ["F1"]}]}},
                    usage=Usage(model=DRAFTING_MODEL)),
        AgentResult(output={"verdicts": [{"supported": True, "reason": None}]},
                    usage=Usage(model=JUDGE_MODEL)),
    ])  # fmt: skip
    [answer] = draft_application(AgentRunner(backend), engine, application_id,
                                 load_profile(DEMO_DIR))  # fmt: skip
    spec = next(spec for spec in backend.specs if spec.name == "drafting")
    return application_id, answer.id, json.loads(spec.input)


def test_corrections_at_the_send_reach_drafting_as_edits_newest_first_and_not_read_does_not(
    engine: Engine, client: TestClient
):
    drafted, answer, _ = _drafted(engine)
    edit = {"decision": "edit", "text": "Ingénieure"}
    assert client.post(f"/api/applications/{drafted}/draft/{answer}", json=edit).status_code == 200
    first, second = _authorized(engine, client), _authorized(engine, client)
    assert _sent(client, first, _read(Ville=CITY)) == 204
    villeurbanne = {"label": "Ville", "value": "Villeurbanne"}
    assert _sent(client, second, _read("Nom et prénom", Ville=villeurbanne)) == 204

    assert _drafted(engine)[2]["edits"] == [
        {"label": "Ville", "before": "Lyon", "after": "Villeurbanne"},
        {"label": "Ville", "before": "Lyon", "after": "Lyon 3e"},
        {"label": "Poste actuel", "before": "Data Engineer", "after": "Ingénieure"},
    ]
