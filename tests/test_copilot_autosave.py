"""Copilot keeps the candidate's edits in the page (ADR 0014, #616): the extension saves the form's
values, applAI stores them apart from the send's reads, and « Réessayer » fills them again."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import CV_NAME, fill_client, opens_its_tab
from chrome_reading import CV, EXTENSION, NAME, Chrome, add_application, get_application
from chrome_reading import WHY as WHY_FIELD
from chrome_reading import engine as engine  # fixture
from code_filling import read_locks
from copilot_sending import (
    PAGE1,
    PAGE2,
    WHY,
    Env,
    autonomy_levels,
    copilot_post,
    review_of,
    sending_app,
)
from copilot_sending import env as env  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, FailureKind, Usage
from applai.form.fill_queue import FORM_FILLER
from applai.models import Application, Label, Offer, SendCorrection
from applai.orchestrator import Actor, ApplicationState, move

pytestmark = pytest.mark.usefixtures("profile_with_cv")

EDITED = "Je suis ravie de rejoindre Brightlake."
LYON = {"label": "Ville", "value": "Lyon 3e"}


def _saved(engine: Engine, app_id: int) -> Any:
    with Session(engine) as session:
        return session.get_one(Application, app_id).copilot_saved


def _shown(field: dict[str, Any]) -> dict[str, Any]:
    return {"file": None, **field}  # as the route stores it


def _counts(engine: Engine) -> list[int]:
    with Session(engine) as s:
        return [s.scalar(select(func.count()).select_from(m)) or 0 for m in (SendCorrection, Label)]


def test_an_edited_value_is_stored_for_its_field_and_counts_as_no_correction(env: Env) -> None:
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine)
    edited = {"label": "Pourquoi Brightlake ?", "value": EDITED}
    again = {"label": "Ville", "value": "Lyon 2e"}  # the next minute: the same page, edited again

    assert copilot_post(client, app_id, "saved", {"fields": [PAGE1[0], LYON, PAGE1[2]]}) == 204
    assert copilot_post(client, app_id, "saved", {"fields": [edited, PAGE2[1]]}) == 204
    assert copilot_post(client, app_id, "saved", {"fields": [PAGE1[0], again, PAGE1[2]]}) == 204

    page1, page2 = [PAGE1[0], again, PAGE1[2]], [edited, PAGE2[1]]
    assert _saved(engine, app_id) == [{"fields": [_shown(f) for f in page1]},
                                      {"fields": [_shown(f) for f in page2]}]  # fmt: skip
    rev = review_of(client, app_id)
    assert (rev["state"], rev["send_corrections"], rev["send_read_error"]) == ("filled", [], None)
    assert _counts(engine) == [0, 0] and autonomy_levels(client)["answers"] == (0, 0)


def test_a_saved_value_is_a_correction_only_when_the_send_reads_it(env: Env) -> None:
    _, engine, _, client, _ = env
    read, unread = sending_app(engine)[0], sending_app(engine)[0]
    for app_id in (read, unread):
        assert copilot_post(client, app_id, "saved", {"fields": [PAGE1[0], LYON, PAGE1[2]]}) == 204
    assert _counts(engine) == [0, 0]

    assert copilot_post(client, read, "sent", {"fields": [PAGE1[0], LYON, PAGE1[2], *PAGE2]}) == 204
    assert (
        copilot_post(client, unread, "sent", {"read_error": True}) == 204
    )  # saved, but never read

    assert review_of(client, read)["send_corrections"] == [
        {"label": "Ville", "filled": "Lyon", "sent": "Lyon 3e"}]  # fmt: skip
    assert review_of(client, unread)["send_corrections"] == []
    assert review_of(client, unread)["send_read_error"] == "send_not_read"
    assert autonomy_levels(client)["application"] == (1, 1)  # the unread one counts at no level


def test_a_save_that_is_refused_keeps_what_was_saved_before(env: Env) -> None:
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine)
    assert copilot_post(client, app_id, "saved", {"fields": [PAGE1[0], LYON, PAGE1[2]]}) == 204
    before = _saved(engine, app_id)

    huge = {"label": "Ville", "value": "x" * 20_001}
    assert copilot_post(client, app_id, "saved", {"fields": [huge]}) == 422  # too long: refused
    assert copilot_post(client, app_id, "saved", {"fields": "Lyon"}) == 422
    foreign = {"label": "Rechercher", "value": "emploi"}  # a field of another page: not the form's
    assert copilot_post(client, app_id, "saved", {"fields": [foreign]}) == 204

    assert _saved(engine, app_id) == before


def test_only_a_filled_copilot_form_saves_and_a_form_already_sent_keeps_nothing(env: Env) -> None:
    _, engine, _, client, _ = env
    body = {"fields": [PAGE1[0], LYON, PAGE1[2]]}
    plain, waiting = (
        sending_app(engine, copilot=False)[0],
        sending_app(engine, "answers_checked")[0],
    )
    sent = sending_app(engine)[0]
    assert copilot_post(client, sent, "sent", {"fields": []}) == 204

    codes = [copilot_post(client, app_id, "saved", body) for app_id in (plain, waiting, sent, 9999)]

    assert codes == [409, 409, 204, 404]  # the page's last save follows its confirmation
    assert [_saved(engine, app_id) for app_id in (plain, waiting, sent)] == [None] * 3


def test_a_form_the_candidate_finishes_by_hand_saves_too(env: Env) -> None:
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine, "answers_checked", fill_error="fill_agent_failed")
    assert copilot_post(client, app_id, "by-hand") == 204
    assert copilot_post(client, app_id, "saved", {"fields": [PAGE1[0], LYON, PAGE1[2]]}) == 204
    assert _saved(engine, app_id)[0]["fields"][1] == _shown(LYON)


# « Réessayer »: the form_filler fills the saved values, and the drafted answer of a field not saved
CV_FIELD = {**CV, "label": "CV"}
PLAN = [{"field": 0, "label": "Nom complet", "kind": "fill", "value": "Jeanne Dupont"},
        {"field": 1, "label": "Pourquoi nous ?", "kind": "fill", "value": WHY},
        {"field": 2, "label": "CV", "kind": "attach", "value": "cv"}]  # fmt: skip
FILLED = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
          {"field": 1, "value": WHY, "file": None, "unfilled": None},
          {"field": 2, "value": None, "file": CV_NAME, "unfilled": None}]  # fmt: skip
SAVED = [{"fields": [{"label": "Nom complet", "value": "Jeanne Dupont-Martin"}]}]


def _retry(tmp_path: Path, engine: Engine, saved: Any, backend: Chrome) -> tuple[int, Chrome]:
    """A copilot form filled from PLAN, with the values saved, and « Réessayer » asked."""
    now = datetime.now(UTC).replace(tzinfo=None)
    app_id = add_application(
        engine, state="filled", form_fields=[NAME, WHY_FIELD, CV_FIELD], fill_plan=PLAN,
        filled_fields=FILLED, read_in_chrome_at=now, copilot_at=now, copilot_tab_id=812,
        copilot_language="fr", copilot_photo="auto", copilot_saved=saved)  # fmt: skip
    (tmp_path / "applications" / str(app_id)).mkdir(parents=True)
    (tmp_path / "applications" / str(app_id) / "cv.pdf").write_bytes(b"%PDF-1.4 the CV")
    with fill_client(tmp_path, backend) as client:
        assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204
        client.get("/api/browser/locks", headers=EXTENSION)  # the extension's ask starts the agent
    return app_id, backend


def _fills(*values: str) -> AgentResult:
    """The form_filler's answer: the name and the answer filled as given."""
    usage = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
    cv = {**FILLED[2], "file": [CV_NAME]}  # a list, as the agent's schema wants it
    fields = [{**FILLED[0], "value": values[0]}, {**FILLED[1], "value": values[1]}, cv]
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=usage)


def test_a_retry_fills_the_saved_values_and_the_drafted_answer_of_a_field_never_saved(
    tmp_path: Path, engine: Engine
) -> None:
    during = Chrome(_fills("Jeanne Dupont-Martin", WHY), during=opens_its_tab(engine))
    app_id, backend = _retry(tmp_path, engine, SAVED, during)

    [spec] = [s for s in backend.specs if s.name == "form_filler"]
    actions = {a["field"]: a for a in json.loads(spec.input)["actions"]}
    assert actions[0]["value"] == "Jeanne Dupont-Martin"  # saved wins
    assert actions[1]["value"] == WHY  # never saved: the drafted answer
    assert actions[2]["kind"] == "attach"
    kept = get_application(engine, app_id)
    assert (kept.state, kept.fill_plan, kept.copilot_saved) == ("filled", PLAN, SAVED)


# « Remplir avec applAI » once the tab of a filled form is closed: filled again in the new tab.
NEW_TAB = 900


def _closed(tmp_path: Path, engine: Engine, client: TestClient) -> int:
    """A copilot form filled from PLAN whose tab the extension reported closed."""
    now = datetime.now(UTC).replace(tzinfo=None)
    app_id = add_application(
        engine,
        state="filled",
        form_fields=[NAME, WHY_FIELD, CV_FIELD],
        fill_plan=PLAN,
        filled_fields=FILLED,
        read_in_chrome_at=now,
        copilot_at=now,
        copilot_tab_id=812,
        lock_tab=812,
        lock_set_at=now,
        fill_count=1,
        copilot_language="fr",
        copilot_photo="auto",
        copilot_saved=SAVED,
        copilot_send_unconfirmed_at=now,
    )
    (tmp_path / "applications" / str(app_id)).mkdir(parents=True)
    (tmp_path / "applications" / str(app_id) / "cv.pdf").write_bytes(b"%PDF-1.4 the CV")
    closed = client.post(
        f"/api/browser/locks/{app_id}/failure", json={"tab_id": 812}, headers=EXTENSION
    )
    assert closed.status_code == 204
    application = get_application(engine, app_id)
    assert (application.copilot_tab_id, application.fill_error) == (None, "fill_lock_failed")
    return app_id


def _click(engine: Engine, client: TestClient, app_id: int) -> int:
    with Session(engine) as session:
        url = session.get_one(Offer, session.get_one(Application, app_id).offer_id).url
    body = {"url": url, "html": "", "tab_id": NEW_TAB, "language": "fr", "photo": "auto"}
    return client.post("/api/browser/copilot", json=body, headers=EXTENSION).status_code


def _filling(engine: Engine, client: TestClient, app_id: int) -> tuple[bool, str | None]:
    with Session(engine) as session:
        url = session.get_one(Offer, session.get_one(Application, app_id).offer_id).url
    status = client.get("/api/browser/copilot", params={"url": url}, headers=EXTENSION).json()
    return status["filling_again"], status["failed"]


def test_a_click_on_a_filled_form_whose_tab_is_closed_fills_it_again_in_the_new_tab(
    tmp_path: Path, engine: Engine
) -> None:
    during = opens_its_tab(engine)
    backend = Chrome(
        AgentError("form_filler", FailureKind.TIMEOUT),
        _fills("Jeanne Dupont-Martin", WHY),
        during=during,
    )
    with fill_client(tmp_path, backend) as client:
        app_id = _closed(tmp_path, engine, client)
        assert _filling(engine, client, app_id) == (False, "fill")

        assert _click(engine, client, app_id) == 202
        asked = get_application(engine, app_id)
        assert (asked.state, asked.copilot_tab_id, asked.fill_error) == ("filled", NEW_TAB, None)
        assert asked.copilot_send_unconfirmed_at is not None  # « Je l'ai envoyée » stays offered
        assert _filling(engine, client, app_id) == (True, None)
        read_locks(client)  # the extension's ask starts the agent, which times out

        failed = get_application(engine, app_id)
        assert (failed.state, failed.fill_count) == ("filled", 1)
        assert _filling(engine, client, app_id) == (True, "fill")  # shown, and nothing runs again
        read_locks(client)
        assert len(backend.specs) == 1

        assert _click(engine, client, app_id) == 202  # a second click fills it, once
        read_locks(client)
        read_locks(client)

        runs = [json.loads(s.input) for s in backend.specs if s.name == "form_filler"]
        assert [run["tab_id"] for run in runs] == [NEW_TAB, NEW_TAB]
        assert runs[1]["actions"][0]["value"] == "Jeanne Dupont-Martin"  # the candidate's edit wins
        filled = get_application(engine, app_id)
        assert (filled.state, filled.fill_count, filled.fill_error) == ("filled", 2, None)
        assert filled.copilot_send_unconfirmed_at is not None
        assert _filling(engine, client, app_id) == (False, None)


def test_the_review_screen_reads_a_copilot_tab_as_closed_as_long_as_fill_again_is_refused(
    tmp_path: Path, engine: Engine
) -> None:
    with fill_client(tmp_path, Chrome()) as client:
        app_id = _closed(tmp_path, engine, client)
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, app_id)
            move(session, application, ApplicationState.REVIEWED, Actor.REVIEW)

        def read() -> tuple[bool, str | None]:
            review = client.get(f"/api/applications/{app_id}/review").json()
            return review["copilot_tab_closed"], review["fill_error"]

        assert read() == (True, "fill_lock_failed")
        assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 409

        assert _click(engine, client, app_id) == 202  # reviewed: it takes the tab, fills nothing
        assert read() == (False, "fill_lock_failed")
        assert client.post(f"/api/applications/{app_id}/fill-again").status_code == 204

        own = add_application(engine, state="filled")  # applAI's own tab, which it opens again
        review = client.get(f"/api/applications/{own}/review").json()
        assert review["copilot_tab_closed"] is False


def test_a_click_while_the_form_filler_holds_the_form_is_refused_and_changes_nothing(
    tmp_path: Path, engine: Engine
) -> None:
    with fill_client(tmp_path, Chrome()) as client:
        app_id = _closed(tmp_path, engine, client)
        app: Any = client.app

        with app.state.watch.runner.lock(FORM_FILLER, application_id=app_id):
            assert _click(engine, client, app_id) == 409

    kept = get_application(engine, app_id)
    assert (kept.copilot_tab_id, kept.fill_error) == (None, "fill_lock_failed")
    assert kept.fill_again_at is None


def test_an_edit_kept_across_a_retry_is_still_a_correction_against_the_draft_at_the_send(
    tmp_path: Path, engine: Engine
) -> None:
    during = Chrome(_fills("Jeanne Dupont-Martin", WHY), during=opens_its_tab(engine))
    app_id, _ = _retry(tmp_path, engine, SAVED, during)
    sent = [{"label": "Nom complet", "value": "Jeanne Dupont-Martin"},
            {"label": "Pourquoi nous ?", "value": WHY},
            {"label": "CV", "value": "", "file": CV_NAME}]  # fmt: skip

    with fill_client(tmp_path, Chrome()) as client:
        body = {"fields": sent}
        assert client.post(f"/api/browser/copilot/{app_id}/sent", json=body,
                           headers=EXTENSION).status_code == 204  # fmt: skip

    with Session(engine) as session:
        corrections = [(c.label, c.filled, c.sent) for c in session.scalars(select(SendCorrection))]
    assert corrections == [("Nom complet", "Jeanne Dupont", "Jeanne Dupont-Martin")]


def test_a_send_of_pages_holding_more_than_the_cap_is_still_compared(env: Env) -> None:
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine)
    filler = [{"label": f"Champ {i}", "value": "x"} for i in range(300)]
    other = [{"label": f"Autre {i}", "value": "y"} for i in range(300)]
    assert copilot_post(client, app_id, "unconfirmed", {"fields": [*PAGE2, *other]}) == 204

    assert (
        copilot_post(client, app_id, "sent", {"fields": [PAGE1[0], LYON, PAGE1[2], *filler]}) == 204
    )

    rev = review_of(client, app_id)  # 603 fields over two pages: compared, not "not read"
    assert (rev["state"], rev["send_read_error"]) == ("sent", None)
    assert {"label": "Ville", "filled": "Lyon", "sent": "Lyon 3e"} in rev["send_corrections"]
