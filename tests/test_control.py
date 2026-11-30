"""GET /api/control: each level's correction rate over its sliding window (ADR 0004),
and why the candidate corrects (decline reasons and most frequent answer changes)."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_cv_tailoring import (  # type: ignore[import-not-found]
    BULLETS,
    FORECAST,
    _change,  # pyright: ignore[reportPrivateUsage]
    _drafted,  # pyright: ignore[reportPrivateUsage]
    _tailored,  # pyright: ignore[reportPrivateUsage]
)
from test_cv_tailoring import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_cv_tailoring import engine as engine  # type: ignore[import-not-found]  # fixture
from test_filling import _client  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_final_validation import _app  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_review import _decide, _offer  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.database import open_database
from applai.models import AgentRun, Application, DraftAnswer, Offer


@pytest.fixture
def client(data_dir: Path, engine: Engine) -> Any:
    with _client(data_dir) as client:
        yield client


def _levels(client: TestClient) -> dict[str, dict[str, Any]]:
    response = client.get("/api/control")
    assert response.status_code == 200, response.text
    return {level.pop("level"): level for level in response.json()["levels"]}


def _offers(engine: Engine, client: TestClient, decisions: str) -> None:
    """Decide one proposed offer per letter: a for interested, d for declined (a correction)."""
    for index, letter in enumerate(decisions):
        offer_id = _offer(engine, f"data-engineer-{index}", "triaged", score=82)
        body = {"reasons": ["mission"]} if letter == "d" else {}
        decision = "not_interested" if letter == "d" else "interested"
        assert _decide(client, offer_id, decision, **body).status_code == 201


@pytest.mark.parametrize(("decisions", "expected"), [
    pytest.param("d" + "a" * 19, (20, 1, 5.0, "autonomy"), id="one-correction-in-20"),
    pytest.param("a" * 19, (19, 0, 0.0, "not_enough"), id="19-labels"),
    pytest.param("ddd" + "a" * 17, (20, 3, 15.0, "you_check"), id="three-corrections-in-20"),
    pytest.param("d" + "a" * 20, (20, 0, 0.0, "autonomy"), id="older-correction-out-of-window"),
])  # fmt: skip
def test_the_offer_level_counts_its_last_window_of_labels(
    engine: Engine, client: TestClient, decisions: str, expected: tuple[Any, ...]
):
    _offers(engine, client, decisions)

    offer = _levels(client)["offer"]

    assert (offer["labels"], offer["corrections"], offer["rate"], offer["status"]) == expected


def test_an_edited_cv_change_is_a_correction_of_the_answers_level(
    engine: Engine, data_dir: Path, client: TestClient
):
    reword = _change("reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",))
    application_id = _drafted(engine, data_dir, _tailored(reword))
    [change] = client.get(f"/api/applications/{application_id}/draft").json()["cv_changes"]
    edited = client.post(
        f"/api/applications/{application_id}/cv/changes/{change['id']}",
        json={"decision": "edit", "text": "Prévision des livraisons de 120 entrepôts."},
    )
    assert edited.status_code == 200

    levels = _levels(client)

    assert (levels["answers"]["labels"], levels["answers"]["corrections"]) == (1, 1)
    assert levels["offer"] == {"labels": 0, "corrections": 0, "rate": None, "status": "not_enough"}


def test_a_validated_application_counts_once_a_corrected_form_field_makes_it_a_correction(
    engine: Engine, client: TestClient
):
    clean, corrected, not_validated = _app(engine), _app(engine), _app(engine)
    for application_id, fields in ((clean, []), (corrected, ["Site web"]), (not_validated, [])):
        checked = client.post(
            f"/api/applications/{application_id}/form-checked", json={"corrected_fields": fields}
        )
        assert checked.status_code == 204
    assert _levels(client)["application"]["labels"] == 0  # no final validation yet
    for application_id in (clean, corrected):
        assert client.post(f"/api/applications/{application_id}/validate").status_code == 204

    levels = _levels(client)

    application = levels["application"]
    assert (application["labels"], application["corrections"], application["rate"]) == (2, 1, 50)
    assert (levels["form"]["labels"], levels["form"]["corrections"]) == (3, 1)


def test_the_thresholds_are_settings_read_at_each_request(
    engine: Engine, data_dir: Path, client: TestClient
):
    _offers(engine, client, "da")
    settings = data_dir / "settings.yaml"
    body = client.get("/api/control").json()
    assert (body["window"], body["min_labels"], body["max_rate"]) == (20, 20, 10)

    settings.write_text("control_window: 2\ncontrol_min_labels: 2\ncontrol_max_rate: 50\n")
    assert _levels(client)["offer"]["status"] == "autonomy"  # 1 in 2 is 50 %, at most 50 %

    settings.write_text("control_window: 1\ncontrol_min_labels: 1\ncontrol_max_rate: 0\n")
    offer = _levels(client)["offer"]
    assert (offer["labels"], offer["corrections"], offer["status"]) == (1, 0, "autonomy")


@pytest.mark.parametrize("line", [
    "control_window: 0", "control_window: many", "control_min_labels: -1",
    "control_min_labels: 2.5", "control_max_rate: 101", "control_max_rate: true",
])  # fmt: skip
def test_an_invalid_threshold_is_a_clear_error(data_dir: Path, client: TestClient, line: str):
    (data_dir / "settings.yaml").write_text(f"{line}\n")

    response = client.get("/api/control")

    assert response.status_code == 500
    assert response.json()["detail"].startswith(f"settings.yaml: {line.split(':')[0]} must be")


def _draft_answer(engine: Engine, slug: str, text: str) -> tuple[int, int]:
    """Create a drafted application with one question answer, returning (app_id, answer_id)."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1, url=f"https://jobs.example.org/{slug}", title="Data engineer",
            company="Pivoine Analytics", state="accepted",
        )  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="drafted")
        session.add(application)
        session.flush()
        run = AgentRun(
            user_id=1, offer_id=offer.id, application_id=application.id, agent="drafting",
            model="claude-opus-5-5", started_at=datetime.now(UTC), duration_ms=100, outcome="ok",
        )  # fmt: skip
        session.add(run)
        session.flush()
        answer = DraftAnswer(
            user_id=1, application_id=application.id, agent_run_id=run.id, kind="question",
            field_index=0, label="Pourquoi nous rejoindre ?", text=text,
            sentences=[{"text": text, "facts": ["F1"]}],
        )  # fmt: skip
        session.add(answer)
        session.flush()
        return application.id, answer.id


def _edit_answer(
    engine: Engine,
    client: TestClient,
    slug: str,
    before: str,
    after: str,
    reason: str | None = None,
) -> None:
    app_id, answer_id = _draft_answer(engine, slug, before)
    body: dict[str, Any] = {"decision": "edit", "text": after}
    if reason is not None:
        body["reason"] = reason
    assert (
        client.post(f"/api/applications/{app_id}/draft/{answer_id}", json=body).status_code == 200
    )


def test_decline_reasons_count_not_interested_offers_most_frequent_first_at_most_three(
    engine: Engine, client: TestClient
):
    for index, reasons in enumerate((["salary"], ["salary"], ["location"])):
        offer_id = _offer(engine, f"offer-{index}", "triaged", score=82)
        res = _decide(
            client, offer_id, "not_interested", reasons=reasons, note="Note confidentielle"
        )
        assert res.status_code == 201
    accepted_id = _offer(engine, "offer-accepted", "triaged", score=82)
    assert _decide(client, accepted_id, "interested").status_code == 201

    response = client.get("/api/control")
    assert response.status_code == 200
    assert response.json()["decline_reasons"] == [
        {"reason": "salary", "count": 2},
        {"reason": "location", "count": 1},
    ]
    assert "Note confidentielle" not in response.text
    assert "Pivoine" not in response.text

    for index, reasons in enumerate((["company", "mission"], ["company"], ["company"], ["other"])):
        offer_id = _offer(engine, f"more-{index}", "triaged", score=82)
        assert _decide(client, offer_id, "not_interested", reasons=reasons).status_code == 201

    assert client.get("/api/control").json()["decline_reasons"] == [
        {"reason": "company", "count": 3},
        {"reason": "salary", "count": 2},
        {"reason": "location", "count": 1},
    ]


def test_answer_changes_group_replacements_and_deletions_most_frequent_first_at_most_three(
    engine: Engine, client: TestClient
):
    _edit_answer(
        engine, client, "p1",
        "Je suis passionné par la donnée n'hésitez pas merci",
        "Je suis j'ai réduit la donnée merci",
        reason="Note secrète sur la réponse",
    )  # fmt: skip
    _edit_answer(
        engine, client, "p2", "Je suis passionné par l'analyse.", "Je suis j'ai réduit l'analyse."
    )

    response = client.get("/api/control")
    assert response.status_code == 200
    assert response.json()["answer_changes"] == [
        {"before": "passionné par", "after": "j'ai réduit", "count": 2},
        {"before": "n'hésitez pas", "after": None, "count": 1},
    ]
    assert "Note secrète" not in response.text
    assert "Pivoine" not in response.text

    extras = [
        ("ins", "Début fin", "Début milieu fin"),  # lone insert: ignored
        ("rep", "Texte un deux", "Texte trois quatre"),
        *[(f"a-{i}", "Un Alpha ici", "Un Beta ici") for i in range(3)],
        *[(f"d-{i}", "Un très bon poste", "Un bon poste") for i in range(4)],
    ]
    for slug, before, after in extras:
        _edit_answer(engine, client, slug, before, after)

    assert client.get("/api/control").json()["answer_changes"] == [
        {"before": "très", "after": None, "count": 4},
        {"before": "Alpha", "after": "Beta", "count": 3},
        {"before": "passionné par", "after": "j'ai réduit", "count": 2},
    ]


def test_labels_without_a_diff_including_pre_0027_are_ignored_without_error(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id, answer_id = _draft_answer(engine, "accepted-one", "Une réponse claire.")
    res = client.post(f"/api/applications/{app_id}/draft/{answer_id}", json={"decision": "accept"})
    assert res.status_code == 200

    with Session(engine) as session:
        offer = session.query(Offer).first()
        assert offer is not None
        offer_id = offer.id

    with engine.begin() as connection:
        config = Config()
        config.set_main_option("script_location", "applai:migrations")
        config.attributes["connection"] = connection
        command.downgrade(config, "0026")
    engine.dispose()

    with closing(sqlite3.connect(data_dir / "applai.db")) as conn, conn:
        conn.execute(
            "INSERT INTO labels (user_id, offer_id, application_id, level, decision, reasons,"
            " note, correction, created_at) VALUES (1, ?, ?, 'answers', 'rejected', '[]',"
            " 'Note avant 0027', 1, '2026-11-19')",
            (offer_id, app_id),
        )
    open_database(data_dir).dispose()

    response = client.get("/api/control")
    assert response.status_code == 200
    body = response.json()
    assert body["decline_reasons"] == []
    assert body["answer_changes"] == []


def test_empty_database_returns_empty_decline_reasons_and_answer_changes(client: TestClient):
    response = client.get("/api/control")

    assert response.status_code == 200
    body = response.json()
    assert body["decline_reasons"] == []
    assert body["answer_changes"] == []
