"""Writing rules: the candidate reads, adds, edits and deletes them (/api/writing-rules)."""

import json
from pathlib import Path

from fastapi.testclient import TestClient
from helpers import client_with
from pivoine_drafted import (
    DEMO_DIR,
    DRAFTED,
    FORECAST,
    _drafted,  # pyright: ignore[reportPrivateUsage]
    _form_captured,  # pyright: ignore[reportPrivateUsage]
    _result,  # pyright: ignore[reportPrivateUsage]
    _supported,  # pyright: ignore[reportPrivateUsage]
)
from pivoine_drafted import backend as backend  # pyright: ignore[reportUnusedImport]
from pivoine_drafted import client as client  # pyright: ignore[reportUnusedImport]
from pivoine_drafted import data_dir as data_dir  # pyright: ignore[reportUnusedImport]
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.models import WritingRule
from applai.profile import load_profile
from applai.texts.draft.agent import SYSTEM_PROMPT
from applai.texts.drafting import draft_application

CORDIALEMENT = "Écrire « Cordialement, » quand l'offre tutoie."


def _rules_in_db(engine: Engine) -> list[tuple[int | None, str, str]]:
    with Session(engine) as session:
        rows = session.scalars(select(WritingRule).order_by(WritingRule.id))
        return [(rule.application_id, rule.passage, rule.text) for rule in rows]


def test_post_creates_a_general_rule_and_refuses_a_blank_or_too_long_text(
    engine: Engine, client: TestClient
):
    refused = (
        client.post("/api/writing-rules", json={"text": "   "}).status_code,
        client.post("/api/writing-rules", json={"text": "x" * 2001}).status_code,
        client.post("/api/writing-rules", json={}).status_code,
    )
    assert refused == (422, 422, 422) and _rules_in_db(engine) == []

    created = client.post("/api/writing-rules", json={"text": f"  {CORDIALEMENT} "})

    assert created.status_code == 201
    body = created.json()
    assert (body["text"], body["passage"], body["application_id"]) == (CORDIALEMENT, "", None)
    assert (body["title"], body["company"]) == (None, None)
    assert _rules_in_db(engine) == [(None, "", CORDIALEMENT)]


def _rule_from_remark(data_dir: Path, engine: Engine) -> int:
    """A rule kept from a remark on a drafted Pivoine Analytics application: its application."""
    app_id, [first, _] = _drafted(engine)
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    with client_with(data_dir, FakeBackend([ok, _supported()])) as client:
        assert client.post(f"/api/applications/{app_id}/rewrite", json={"remarks": [
            {"answer_id": first, "passage": "data engineer", "text": "jamais cette formule"},
        ]}).status_code == 200  # fmt: skip
    return app_id


def test_general_rule_is_listed_beside_a_rule_from_a_remark(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = _rule_from_remark(data_dir, engine)
    assert client.post("/api/writing-rules", json={"text": CORDIALEMENT}).status_code == 201

    general, remark = client.get("/api/writing-rules").json()

    assert (general["text"], general["passage"]) == (CORDIALEMENT, "")
    assert (general["application_id"], general["title"], general["company"]) == (None, None, None)
    assert (remark["application_id"], remark["company"]) == (app_id, "Pivoine Analytics")


def test_drafting_receives_the_general_rule_with_the_others_oldest_first(
    data_dir: Path, engine: Engine, client: TestClient
):
    _rule_from_remark(data_dir, engine)
    assert client.post("/api/writing-rules", json={"text": CORDIALEMENT}).status_code == 201

    backend = FakeBackend([DRAFTED, _supported(2)])
    draft_application(AgentRunner(backend), engine, _form_captured(engine), load_profile(DEMO_DIR))

    spec = next(s for s in backend.specs if s.name == "drafting")
    assert json.loads(spec.input)["writing_rules"] == [
        {"passage": "data engineer", "text": "jamais cette formule"},
        {"passage": "", "text": CORDIALEMENT},
    ]
    assert "no passage holds for every text" in " ".join(SYSTEM_PROMPT.split())


def test_patch_then_delete_edit_and_remove_a_general_rule(engine: Engine, client: TestClient):
    rule_id = client.post("/api/writing-rules", json={"text": CORDIALEMENT}).json()["id"]

    edited = client.patch(f"/api/writing-rules/{rule_id}", json={"text": "Partir de la lettre."})

    assert edited.status_code == 200
    body = edited.json()
    assert (body["text"], body["application_id"]) == ("Partir de la lettre.", None)
    assert _rules_in_db(engine) == [(None, "", "Partir de la lettre.")]
    assert client.delete(f"/api/writing-rules/{rule_id}").status_code == 204
    assert _rules_in_db(engine) == [] and client.get("/api/writing-rules").json() == []


def test_writing_rules_api_refuses_unknown_ids_and_blank_edit(data_dir: Path, engine: Engine):
    app_id, [first, _] = _drafted(engine)
    ok = _result({"0": [{"text": FORECAST, "facts": ["F3"]}]})
    with client_with(data_dir, FakeBackend([ok, _supported()])) as client:
        client.post(f"/api/applications/{app_id}/rewrite", json={"remarks": [
            {"answer_id": first, "passage": "data engineer", "text": "jamais cette formule"},
        ]})  # fmt: skip
        rule_id = client.get("/api/writing-rules").json()[0]["id"]
        codes = (
            client.patch("/api/writing-rules/999", json={"text": "x"}).status_code,
            client.delete("/api/writing-rules/999").status_code,
            client.patch(f"/api/writing-rules/{rule_id}", json={"text": "   "}).status_code,
        )
        assert codes == (404, 404, 422)
        assert client.get("/api/writing-rules").json()[0]["text"] == "jamais cette formule"
        ed = client.patch(f"/api/writing-rules/{rule_id}", json={"text": "style direct"})
        assert ed.status_code == 200
        assert client.delete(f"/api/writing-rules/{rule_id}").status_code == 204
        assert client.delete(f"/api/writing-rules/{rule_id}").status_code == 404
