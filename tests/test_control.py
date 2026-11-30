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

from applai.settings import SettingsError, control_max_rate, control_min_labels, control_window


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


def test_twenty_offer_labels_with_one_correction_give_the_offer_level_autonomy(
    engine: Engine, client: TestClient
):
    _offers(engine, client, "d" + "a" * 19)

    offer = _levels(client)["offer"]

    assert offer == {"labels": 20, "corrections": 1, "rate": 5.0, "status": "autonomy"}


def test_nineteen_labels_with_no_correction_are_not_enough(engine: Engine, client: TestClient):
    _offers(engine, client, "a" * 19)

    assert _levels(client)["offer"] == {
        "labels": 19, "corrections": 0, "rate": 0.0, "status": "not_enough",
    }  # fmt: skip


def test_three_corrections_in_twenty_labels_leave_the_level_to_the_candidate(
    engine: Engine, client: TestClient
):
    _offers(engine, client, "ddd" + "a" * 17)

    assert _levels(client)["offer"] == {
        "labels": 20, "corrections": 3, "rate": 15.0, "status": "you_check",
    }  # fmt: skip


def test_only_the_last_window_of_labels_counts(engine: Engine, client: TestClient):
    _offers(engine, client, "d" + "a" * 20)

    assert _levels(client)["offer"] == {
        "labels": 20, "corrections": 0, "rate": 0.0, "status": "autonomy",
    }  # fmt: skip


def test_an_edited_cv_change_is_a_correction_of_the_answers_level(
    engine: Engine, data_dir: Path, client: TestClient
):
    application_id = _drafted(engine, data_dir, _tailored(_change(
        "reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",)
    )))  # fmt: skip
    [reword] = client.get(f"/api/applications/{application_id}/draft").json()["cv_changes"]
    edited = client.post(
        f"/api/applications/{application_id}/cv/changes/{reword['id']}",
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

    assert levels["application"] == {
        "labels": 2, "corrections": 1, "rate": 50.0, "status": "not_enough",
    }  # fmt: skip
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
    assert _levels(client)["offer"] == {
        "labels": 1, "corrections": 0, "rate": 0.0, "status": "autonomy",
    }  # fmt: skip


@pytest.mark.parametrize(
    ("line", "name"),
    [
        ("control_window: 0", "control_window"),
        ("control_window: many", "control_window"),
        ("control_min_labels: -1", "control_min_labels"),
        ("control_min_labels: 2.5", "control_min_labels"),
        ("control_max_rate: 101", "control_max_rate"),
        ("control_max_rate: true", "control_max_rate"),
    ],
)
def test_an_invalid_threshold_is_a_clear_error(
    data_dir: Path, client: TestClient, line: str, name: str
):
    (data_dir / "settings.yaml").write_text(f"{line}\n")

    response = client.get("/api/control")

    assert response.status_code == 500
    assert response.json()["detail"].startswith(f"settings.yaml: {name} must be")
    with pytest.raises(SettingsError, match=rf"settings\.yaml: {name}"):
        (control_window(data_dir), control_min_labels(data_dir), control_max_rate(data_dir))
