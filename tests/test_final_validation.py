"""Final validation: form check, validation, manual send, drop and PDF file preview."""

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from validated_app import CV_BYTES, FORM, PLAN, state_and_labels, validation_app
from validated_app import data_dir as data_dir  # fixture

from applai.models import Application
from applai.orchestrator import ApplicationState

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
LETTER_BYTES = b"%PDF-1.4 fictional cover letter of Jeanne Dupont"


def test_review_exposes_offer_url_form_url_and_attach_slots(engine: Engine, client: TestClient):
    offer_url = "https://jobs.example.org/pivoine/data-engineer"
    with_form = validation_app(engine, url=offer_url, form_url=FORM, fill_plan=PLAN)
    without_form = validation_app(engine, form_url=None, fill_plan=None)

    body = client.get(f"/api/applications/{with_form}/review").json()
    plain = client.get(f"/api/applications/{without_form}/review").json()

    assert (body["url"], body["form_url"]) == (offer_url, FORM)
    assert [f["slots"] for f in body["fields"]] == [[], ["cv"], [], ["cover_letter"], []]
    assert plain["form_url"] is None and [f["slots"] for f in plain["fields"]] == [[]] * 5


def test_file_preview_serves_planned_pdfs_and_returns_404_when_unplanned_or_missing(
    data_dir: Path, engine: Engine, client: TestClient
):
    app_id = validation_app(engine, state="validated", fill_plan=PLAN)
    cv_only = validation_app(engine, fill_plan=[PLAN[1]])
    for target in (app_id, cv_only):
        directory = data_dir / "applications" / str(target)
        directory.mkdir(parents=True)
        (directory / "cover_letter.pdf").write_bytes(LETTER_BYTES)
    missing_file, foreign_user = (
        validation_app(engine, fill_plan=PLAN),
        validation_app(engine, user_id=2),
    )

    cv = client.get(f"/api/applications/{app_id}/files/cv")
    letter = client.get(f"/api/applications/{app_id}/files/cover_letter")

    assert cv.status_code == 200 and cv.headers["content-type"] == "application/pdf"
    assert cv.headers["content-disposition"].startswith("inline;")
    assert "CV_Jeanne_Dupont.pdf" in cv.headers["content-disposition"] and cv.content == CV_BYTES
    assert letter.status_code == 200 and letter.headers["content-type"] == "application/pdf"
    assert letter.headers["content-disposition"].startswith("inline;")
    assert "Lettre_de_motivation_Jeanne_Dupont.pdf" in letter.headers["content-disposition"]
    assert letter.content == LETTER_BYTES
    assert client.get(f"/api/applications/{cv_only}/files/cover_letter").status_code == 404
    assert client.get(f"/api/applications/{missing_file}/files/cover_letter").status_code == 404
    assert client.get(f"/api/applications/{foreign_user}/files/cv").status_code == 404
    assert client.get("/api/applications/99999/files/cv").status_code == 404
    assert client.get(f"/api/applications/{app_id}/files/other").status_code == 422


def test_form_checked_records_accepted_or_edited_label_and_moves_reviewed_application(
    engine: Engine, client: TestClient
):
    clean, edited = (
        validation_app(engine, state="reviewed"),
        validation_app(engine, state="reviewed"),
    )
    wrong_state, foreign_user = (
        validation_app(engine, state="filled"),
        validation_app(engine, user_id=2),
    )

    r_clean = client.post(f"/api/applications/{clean}/form-checked")
    r_edited = client.post(
        f"/api/applications/{edited}/form-checked",
        json={"corrected_fields": ["Téléphone", "Site web"], "note": "Ajouté le lien"},
    )

    assert (r_clean.status_code, r_edited.status_code) == (204, 204)
    state1, [change1], [label1] = state_and_labels(engine, clean)
    assert (state1, change1.from_state, change1.to_state, change1.actor) == (
        "form_checked", "reviewed", "form_checked", "candidate",
    )  # fmt: skip
    assert (label1.level, label1.decision, label1.reasons, label1.note, label1.correction) == (
        "form", "accepted", [], None, False,
    )  # fmt: skip
    state2, [change2], [label2] = state_and_labels(engine, edited)
    assert (state2, change2.from_state, change2.to_state, change2.actor) == (
        "form_checked", "reviewed", "form_checked", "candidate",
    )  # fmt: skip
    assert (label2.level, label2.decision, label2.reasons, label2.note, label2.correction) == (
        "form", "edited", ["Téléphone", "Site web"], "Ajouté le lien", True,
    )  # fmt: skip
    assert client.post(f"/api/applications/{clean}/form-checked").status_code == 409
    assert client.post(f"/api/applications/{wrong_state}/form-checked", json={}).status_code == 409
    assert state_and_labels(engine, wrong_state) == ("filled", [], [])
    assert client.post(f"/api/applications/{foreign_user}/form-checked").status_code == 404
    assert client.post("/api/applications/99999/form-checked").status_code == 404


def test_validate_and_sent_enforce_gate_order_and_record_application_labels(
    engine: Engine, client: TestClient
):
    app_id, foreign = (
        validation_app(engine, state="reviewed"),
        validation_app(engine, state="form_checked", user_id=2),
    )

    assert client.post(f"/api/applications/{app_id}/validate").status_code == 409
    assert client.post(f"/api/applications/{app_id}/sent").status_code == 409
    assert state_and_labels(engine, app_id) == ("reviewed", [], [])
    assert client.post(f"/api/applications/{app_id}/form-checked", json={}).status_code == 204
    assert client.post(f"/api/applications/{app_id}/sent").status_code == 409

    assert client.post(f"/api/applications/{app_id}/validate").status_code == 204
    state, changes, labels = state_and_labels(engine, app_id)
    assert (state, changes[-1].from_state, changes[-1].to_state, changes[-1].actor) == (
        "validated", "form_checked", "validated", "candidate",
    )  # fmt: skip
    assert (labels[-1].level, labels[-1].decision, labels[-1].reasons, labels[-1].correction) == (
        "application", "validated", [], False,
    )  # fmt: skip
    assert client.post(f"/api/applications/{app_id}/validate").status_code == 409

    assert client.post(f"/api/applications/{app_id}/sent").status_code == 204
    state, changes, labels = state_and_labels(engine, app_id)
    assert (state, changes[-1].from_state, changes[-1].to_state, changes[-1].actor) == (
        "sent", "validated", "sent", "candidate",
    )  # fmt: skip
    assert (labels[-1].level, labels[-1].decision, labels[-1].reasons, labels[-1].correction) == (
        "application", "sent", [], False,
    )  # fmt: skip
    assert [r["id"] for r in client.get("/api/applications").json()["sent"]] == [app_id]
    assert client.post(f"/api/applications/{app_id}/sent").status_code == 409
    for action in ("validate", "sent"):
        assert client.post(f"/api/applications/{foreign}/{action}").status_code == 404
        assert client.post(f"/api/applications/99999/{action}").status_code == 404


def test_drop_moves_any_non_terminal_state_records_reasons_and_refuses_terminal_or_foreign_origin(
    engine: Engine, client: TestClient
):
    non_terminal = [s.value for s in ApplicationState if s not in ("sent", "refused", "dropped")]
    for i, origin in enumerate(non_terminal):
        app_id, note = validation_app(engine, state=origin), ("Trop loin" if i % 2 else None)
        reasons = ["location", "salary"] if i % 2 else ["mission"]
        body = {"reasons": reasons, "note": note} if note else {"reasons": reasons}
        assert client.post(f"/api/applications/{app_id}/drop", json=body).status_code == 204
        state, [change], [label] = state_and_labels(engine, app_id)
        assert (state, change.from_state, change.to_state, change.actor) == (
            "dropped", origin, "dropped", "candidate",
        )  # fmt: skip
        assert (label.level, label.decision, label.reasons, label.note, label.correction) == (
            "application", "dropped", reasons, note, True,
        )  # fmt: skip

    for terminal in ("sent", "refused", "dropped"):
        done = validation_app(engine, state=terminal)
        resp = client.post(f"/api/applications/{done}/drop", json={"reasons": ["other"]})
        assert resp.status_code == 409
        assert state_and_labels(engine, done) == (terminal, [], [])
    foreign = validation_app(engine, state="reviewed", user_id=2)
    drop = {"reasons": ["company"]}
    assert client.post(f"/api/applications/{foreign}/drop", json=drop).status_code == 404
    assert client.post("/api/applications/99999/drop", json=drop).status_code == 404


def test_an_application_without_a_form_is_marked_sent_outside_applai_with_a_label_saying_so(
    engine: Engine, client: TestClient
):
    app_id = validation_app(engine, state="created", form_url=None, fill_plan=None)
    with Session(engine) as session, session.begin():
        session.get_one(Application, app_id).form_url_error = "page_no_form"

    assert client.post(f"/api/applications/{app_id}/sent").status_code == 409
    assert client.post(f"/api/applications/{app_id}/sent-outside").status_code == 204

    state, [change], [label] = state_and_labels(engine, app_id)
    assert (state, change.from_state, change.to_state, change.actor) == (
        "sent", "created", "sent", "candidate",
    )  # fmt: skip
    assert (label.level, label.decision, label.reasons, label.correction) == (
        "application", "sent", ["outside_applai"], False,
    )  # fmt: skip
    assert [r["id"] for r in client.get("/api/applications").json()["sent"]] == [app_id]
    steps = client.get(f"/api/applications/{app_id}/trace").json()["steps"]
    assert [(s["to_state"], s["reasons"]) for s in steps] == [("sent", ["outside_applai"])]


def test_sent_outside_works_from_each_stage_and_a_terminal_application_answers_409_unchanged(
    engine: Engine, client: TestClient
):
    for origin in ("form_captured", "drafted", "filled"):
        app_id = validation_app(engine, state=origin)
        assert client.post(f"/api/applications/{app_id}/sent-outside").status_code == 204
        state, [change], [label] = state_and_labels(engine, app_id)
        assert (state, change.from_state, label.reasons) == ("sent", origin, ["outside_applai"])
    for terminal in ("sent", "dropped"):
        done = validation_app(engine, state=terminal)
        assert client.post(f"/api/applications/{done}/sent-outside").status_code == 409
        assert state_and_labels(engine, done) == (terminal, [], [])
    foreign, evil = (
        validation_app(engine, state="drafted", user_id=2),
        {"Origin": "https://evil.example"},
    )
    assert client.post(f"/api/applications/{foreign}/sent-outside").status_code == 404
    assert client.post("/api/applications/99999/sent-outside").status_code == 404
    guarded = validation_app(engine, state="drafted")
    url = f"/api/applications/{guarded}/sent-outside"
    assert client.post(url, headers=evil).status_code == 403
    assert state_and_labels(engine, guarded) == ("drafted", [], [])


def test_an_offer_closed_drop_is_not_a_correction_and_other_reasons_with_it_still_are(
    engine: Engine, client: TestClient
):
    closed, closed_and_salary = (
        validation_app(engine, state="drafted"),
        validation_app(engine, state="filled"),
    )

    for app_id, reasons in (
        (closed, ["offer_closed"]),
        (closed_and_salary, ["salary", "offer_closed"]),
    ):
        resp = client.post(f"/api/applications/{app_id}/drop", json={"reasons": reasons})
        assert resp.status_code == 204

    assert [(lbl.reasons, lbl.correction) for lbl in state_and_labels(engine, closed)[2]] == [
        (["offer_closed"], False)
    ]
    assert [lbl.correction for lbl in state_and_labels(engine, closed_and_salary)[2]] == [True]


def test_a_drop_without_a_known_reason_is_refused_and_keeps_its_state_then_a_retry_drops_once(
    engine: Engine, client: TestClient
):
    app_id = validation_app(engine, state="validated")
    url = f"/api/applications/{app_id}/drop"

    bodies: list[dict[str, Any] | None] = [
        None, {}, {"reasons": []}, {"note": "Offre expirée"}, {"reasons": ["typo"]},
    ]  # fmt: skip
    for body in bodies:
        resp = client.post(url, json=body) if body is not None else client.post(url)
        assert resp.status_code == 422
        assert state_and_labels(engine, app_id) == ("validated", [], [])
        assert [r["id"] for r in client.get("/api/applications").json()["waiting"]] == [app_id]

    assert client.post(url, json={"reasons": ["offer_closed"]}).status_code == 204
    assert client.post(url, json={"reasons": ["offer_closed"]}).status_code == 409
    state, changes, labels = state_and_labels(engine, app_id)
    assert (state, len(changes), [lbl.reasons for lbl in labels]) == (
        "dropped", 1, [["offer_closed"]],
    )  # fmt: skip


def test_a_dropped_application_lists_under_dropped_with_its_reasons(
    engine: Engine, client: TestClient
):
    dropped, kept = (
        validation_app(engine, state="answers_checked"),
        validation_app(engine, state="filled"),
    )
    body = {"reasons": ["company", "offer_closed"], "note": "Retirée du site"}
    assert client.post(f"/api/applications/{dropped}/drop", json=body).status_code == 204

    board = client.get("/api/applications").json()

    assert [r["id"] for r in board["in_progress"]] == [kept]
    assert [(r["id"], r["reasons"]) for r in board["dropped"]] == [
        (dropped, ["company", "offer_closed"])
    ]
    assert board["in_progress"][0]["reasons"] == []
    guarded, evil = validation_app(engine, state="reviewed"), {"Origin": "https://evil.example"}
    for action in ("form-checked", "validate", "sent", "drop"):
        assert client.post(f"/api/applications/{guarded}/{action}", headers=evil).status_code == 403
