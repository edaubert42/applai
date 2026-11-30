"""GET /api/control: each level's correction rate over its sliding window (ADR 0004)."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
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
