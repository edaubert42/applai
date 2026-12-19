"""Copilot's send (ADR 0014): page reads, send confirmation, corrections, autonomy labels,
unconfirmed sends, « Je finis à la main », locks and Notion write-back."""

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.database import open_database
from applai.form import validation
from applai.form.fill_queue import FORM_FILLER
from applai.models import Application, DraftAnswer, Label, Offer, SendCorrection, StateChange
from applai.watch.scan import Watch

EXT_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXT = {"Origin": f"chrome-extension://{EXT_ID}"}
NOON = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
URL = "https://jobs.example.org/brightlake/data-engineer"
HOSTS = {"allowed_hosts": ["jobs.example.org"]}  # a lock on URL's site, listed
WHY, ROLE = "Je suis passionnée par Brightlake.", "Data engineer chez Pivoine."
FIELDS: list[dict[str, Any]] = [
    {"label": lbl, "type": kind, "required": req, "options": []}
    for lbl, kind, req in [("Nom", "text", True), ("Ville", "text", True), ("CV", "file", True),
                           ("Pourquoi Brightlake ?", "textarea", True), ("Poste", "textarea", True),
                           ("Note", "textarea", False)]
]  # fmt: skip
FILLED = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "value": "Lyon"},
          {"field": 2, "file": "CV_Jeanne_Dupont.pdf"}, {"field": 3, "value": WHY},
          {"field": 4, "value": ROLE}]  # fmt: skip
PAGE1 = [{"label": "Nom", "value": "Jeanne Dupont"}, {"label": "Ville", "value": "Lyon"},
         {"label": "CV", "value": "", "file": "CV_Jeanne_Dupont.pdf"}]  # fmt: skip
PAGE2 = [{"label": "Pourquoi Brightlake ?", "value": WHY}, {"label": "Poste", "value": ROLE}]
Env = tuple[Path, Engine, Watch, TestClient, list[int]]


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXT_ID}\n")
    written: list[int] = []

    def _record_notion(_e: Engine, _d: Path, aid: int) -> None:
        written.append(aid)

    monkeypatch.setattr(validation, "write_sent_in_background", _record_notion)
    engine = open_database(tmp_path)
    with httpx2.Client() as http:
        watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
        app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
        with TestClient(app, base_url="http://127.0.0.1", headers=EXT) as client:
            yield tmp_path, engine, watch, client, written
    engine.dispose()


def _app(
    engine: Engine, state: str = "filled", *, copilot: bool = True, **kw: Any
) -> tuple[int, str]:
    url, now = f"{URL}/{uuid4()}", NOON.replace(tzinfo=None)
    with Session(engine) as session, session.begin():
        session.add(offer := Offer(user_id=1, url=url, title="Data engineer", company="Brightlake",
                                   state="accepted"))  # fmt: skip
        session.flush()
        base: dict[str, Any] = {
            "user_id": 1, "form_url": f"{URL}/apply", "form_fields": FIELDS,
            "filled_fields": FILLED if state == "filled" else None,
            "lock_tab": 812, "lock_set_at": now,
        } | ({"copilot_at": now, "copilot_tab_id": 812, "copilot_language": "fr",
              "copilot_photo": "auto"} if copilot else {})  # fmt: skip
        session.add(app := Application(offer_id=offer.id, state=state, **(base | kw)))
        session.flush()
        session.add_all(
            DraftAnswer(user_id=1, application_id=app.id, kind="question", field_index=i,
                        label=FIELDS[i]["label"], sentences=[], text=t, status=s)
            for i, t, s in [(3, WHY, "accepted"), (4, ROLE, "accepted"), (5, "", "missing")]
        )  # fmt: skip
        return app.id, url


def _post(client: TestClient, app_id: int, route: str, body: Any = None, **kw: Any) -> int:
    return client.post(f"/api/browser/copilot/{app_id}/{route}", json=body, **kw).status_code


def _levels(client: TestClient) -> dict[str, tuple[int, int]]:
    return {lv["level"]: (lv["labels"], lv["corrections"])
            for lv in client.get("/api/control").json()["levels"]}  # fmt: skip


def _status(client: TestClient, url: str) -> dict[str, Any]:
    return client.get("/api/browser/copilot", params={"url": url}).json()


def _review(client: TestClient, app_id: int) -> dict[str, Any]:
    return client.get(f"/api/applications/{app_id}/review").json()


def test_multi_page_reads_replace_same_page_keep_others_and_record_labels(env: Env):
    _, engine, _, client, _ = env
    (app_id, _), edited = _app(engine), "Je suis ravie par Brightlake."
    p1 = [PAGE1[0], {"label": "Ville", "value": "Lyon 3e"}, PAGE1[2]]
    p2 = [{"label": "Pourquoi Brightlake ?", "value": edited}, PAGE2[1]]
    assert [_post(client, app_id, r, b) for r, b in [
        ("fields", {"fields": PAGE1}), ("fields", {"fields": p1}),
        ("fields", {"fields": p2}), ("sent", {}),
    ]] == [204] * 4  # fmt: skip
    rev = _review(client, app_id)
    assert (rev["state"], rev["send_read_error"], client.get("/api/browser/locks").json()) == (
        "sent", None, [])  # fmt: skip
    assert rev["send_corrections"] == [
        {"label": "Ville", "filled": "Lyon", "sent": "Lyon 3e"},
        {"label": "Pourquoi Brightlake ?", "filled": WHY, "sent": edited},
    ]
    assert _levels(client) == {"offer": (0, 0), "answers": (2, 1), "form": (0, 0),
                               "application": (1, 1)}  # fmt: skip
    assert client.get("/api/control").json()["answer_changes"] == [
        {"before": "passionnée", "after": "ravie", "count": 1}]  # fmt: skip
    with Session(engine) as s:
        q = select(StateChange.from_state, StateChange.to_state, StateChange.actor)
        assert list(s.execute(q.where(StateChange.application_id == app_id))) == [
            ("filled", "sent", "candidate")]  # fmt: skip


def test_clean_send_counts_clean_writes_notion_once_and_is_idempotent(env: Env):
    _, engine, _, client, written = env
    app_id, url = _app(engine)
    assert (_post(client, app_id, "sent", {"fields": [*PAGE1, *PAGE2]}),
            _post(client, app_id, "sent", {"fields": []}),
            _post(client, app_id, "sent-by-hand"),
            _post(client, app_id, "fields", {"fields": PAGE1})) == (204, 204, 204, 409)  # fmt: skip
    st = _status(client, url)
    assert (written, st["state"], st["send_unconfirmed"], st["fill_error"], st["by_hand"],
            st["send_read_error"]) == ([app_id], "sent", False, None, False, None)  # fmt: skip
    assert (_levels(client)["answers"], _levels(client)["application"]) == ((2, 0), (1, 0))
    with Session(engine) as s:
        assert [s.scalar(select(func.count()).select_from(m))
                for m in (StateChange, SendCorrection, Label)] == [1, 0, 4]  # fmt: skip


@pytest.mark.parametrize("body", [
    None, {}, {"read_error": True}, {"fields": [], "read_error": True},
    {"fields": [{"label": "Ville", "value": "x" * 20_001}]},
])  # fmt: skip
def test_send_without_valid_fields_records_send_not_read_and_no_labels(env: Env, body: Any):
    _, engine, _, client, _ = env
    app_id, url = _app(engine)
    assert _post(client, app_id, "sent", body) == 204
    rev = _review(client, app_id)
    assert (_status(client, url)["send_read_error"], rev["state"], rev["send_read_error"],
            rev["send_corrections"]) == ("send_not_read", "sent", "send_not_read", [])  # fmt: skip
    assert (_levels(client)["answers"], _levels(client)["application"]) == ((0, 0), (0, 0))


def test_unconfirmed_sets_flag_and_sent_by_hand_finishes_with_stored_fields(env: Env):
    _, engine, _, client, written = env
    app_id, url = _app(engine)
    changed = [PAGE1[0], {"label": "Ville", "value": "Villeurbanne"}, PAGE1[2], *PAGE2]
    assert _post(client, app_id, "unconfirmed", {"fields": changed}) == 204
    before = _status(client, url)
    assert (_post(client, app_id, "sent-by-hand"),
            _post(client, app_id, "unconfirmed", {"fields": PAGE1})) == (204, 204)  # fmt: skip
    after = _status(client, url)
    assert (before["state"], before["send_unconfirmed"], written, after["state"],
            after["send_unconfirmed"]) == ("filled", True, [app_id], "sent", False)  # fmt: skip
    assert _review(client, app_id)["send_corrections"] == [
        {"label": "Ville", "filled": "Lyon", "sent": "Villeurbanne"}]  # fmt: skip
    assert (_levels(client)["answers"], _levels(client)["application"]) == ((2, 0), (1, 1))


@pytest.mark.parametrize("route", ["sent", "unconfirmed"])
def test_failed_read_on_the_last_page_records_no_correction(env: Env, route: str):
    _, engine, _, client, _ = env
    app_id, _ = _app(engine)
    changed = [PAGE1[0], {"label": "Ville", "value": "Villeurbanne"}, PAGE1[2]]
    assert _post(client, app_id, "fields", {"fields": changed}) == 204  # page 1 read at « Suivant »
    assert _post(client, app_id, route, {"read_error": True}) == 204  # page 2 read failed
    if route == "unconfirmed":
        assert _post(client, app_id, "sent-by-hand") == 204
    rev = _review(client, app_id)
    assert (rev["state"], rev["send_read_error"], rev["send_corrections"]) == (
        "sent", "send_not_read", [])  # fmt: skip
    assert (_levels(client)["answers"], _levels(client)["application"]) == ((0, 0), (0, 0))


def test_failed_read_then_send_read_again_keeps_page_one_and_records_only_real_corrections(
    env: Env,
):
    _, engine, _, client, _ = env
    app_id, url = _app(engine)
    changed = [PAGE1[0], {"label": "Ville", "value": "Villeurbanne"}, PAGE1[2]]
    assert _post(client, app_id, "fields", {"fields": changed}) == 204  # page 1 read at « Suivant »
    assert _post(client, app_id, "unconfirmed", {"read_error": True}) == 204  # page 2 read failed
    assert _status(client, url)["send_read_error"] == "send_not_read"
    assert _post(client, app_id, "sent", {"fields": PAGE2}) == 204  # send again, page 2 read
    rev = _review(client, app_id)
    assert (rev["state"], rev["send_read_error"], rev["send_corrections"]) == (
        "sent", None, [{"label": "Ville", "filled": "Lyon", "sent": "Villeurbanne"}])  # fmt: skip
    assert (_levels(client)["answers"], _levels(client)["application"]) == ((2, 0), (1, 1))


def test_by_hand_unlocks_send_retry_relocks_and_send_counts_only_application(env: Env):
    _, engine, watch, client, _ = env
    app_id, url = _app(engine, "answers_checked", fill_error="fill_agent_failed")
    locked = [{"application_id": app_id, "tab_id": 812, "set": True, **HOSTS, "copilot": True}]
    assert (client.get("/api/browser/locks").json(), _post(client, app_id, "sent", {})) == (
        locked, 409)  # fmt: skip
    with watch.runner.lock(FORM_FILLER, application_id=app_id):
        assert _post(client, app_id, "by-hand") == 409
    assert (_status(client, url)["by_hand"], _post(client, app_id, "by-hand")) == (False, 204)
    st = _status(client, url)
    assert (st["by_hand"], st["fill_error"], client.get("/api/browser/locks").json()) == (
        True, "fill_agent_failed", [{**locked[0], "send": "candidate"}])  # fmt: skip
    retry = client.post(f"/api/applications/{app_id}/fill", headers={"Origin": "http://127.0.0.1"})
    assert (retry.status_code, _status(client, url)["by_hand"],
            client.get("/api/browser/locks").json()) == (202, False, locked)  # fmt: skip
    with Session(engine) as session, session.begin():
        session.get_one(Application, app_id).fill_error = "fill_agent_timeout"
    assert (_post(client, app_id, "by-hand"),
            _post(client, app_id, "sent", {"fields": [*PAGE1, *PAGE2]})) == (204, 204)  # fmt: skip
    assert (client.get("/api/browser/locks").json(),
            _review(client, app_id)["send_corrections"]) == ([], [])  # fmt: skip
    assert (_levels(client)["answers"], _levels(client)["application"]) == ((0, 0), (1, 1))


def test_a_copilot_lock_is_listed_as_such_and_once_sent_ends_on_its_form_and_offer_hosts(
    env: Env,
):
    _, engine, _, client, _ = env
    app_id = _app(engine, form_url="https://apply.example.org/brightlake/7")[0]
    hosts = ["apply.example.org", "jobs.example.org"]  # the tab may show either: it is closed
    assert client.get("/api/browser/locks").json() == [
        {"application_id": app_id, "tab_id": 812, "set": True, "send": "candidate",
         "allowed_hosts": hosts, "copilot": True},
    ]  # fmt: skip
    assert _post(client, app_id, "sent", {}) == 204
    assert client.get(f"/api/browser/locks/{app_id}").json() == {
        "status": "lifted", "tab_id": None, "ended": True, "hosts": hosts,
    }  # fmt: skip


def test_locks_and_refusals_for_non_copilot_wrong_states_foreign_origin_and_demo(env: Env):
    tmp_path, engine, _, client, _ = env
    plain = _app(engine, copilot=False, lock_tab=101)[0]
    created, dropped = _app(engine, "created", lock_tab=None)[0], _app(engine, "dropped")[0]
    checked = _app(engine, "answers_checked", lock_tab=102)[0]
    foreign, ready = _app(engine, user_id=2)[0], _app(engine, lock_tab=103)[0]
    assert client.get("/api/browser/locks").json() == [
        {"application_id": plain, "tab_id": 101, "set": True, **HOSTS},
        {"application_id": checked, "tab_id": 102, "set": True, **HOSTS, "copilot": True},
        {"application_id": ready, "tab_id": 103, "set": True, "send": "candidate", **HOSTS,
         "copilot": True},
    ]  # fmt: skip
    routes: list[tuple[str, Any]] = [("fields", {"fields": PAGE1}), ("sent", {}),
                                     ("unconfirmed", {}), ("sent-by-hand", None),
                                     ("by-hand", None)]  # fmt: skip
    for route, body in routes:
        assert [_post(client, i, route, body) for i in (plain, dropped, foreign, 999)] == [
            409, 409, 404, 404]  # fmt: skip
        assert _post(client, ready, route, body, headers={"Origin": "https://example.org"}) == 403
    for route, body in routes[1:]:
        assert [_post(client, i, route, body) for i in (created, checked)] == [409, 409]
    assert (_post(client, ready, "by-hand"), _post(client, ready, "fields", {})) == (409, 422)
    with TestClient(create_app(tmp_path, frontend_dir=tmp_path / "none", demo=True),
                    base_url="http://127.0.0.1", headers=EXT) as demo_client:  # fmt: skip
        assert [_post(demo_client, ready, route, body) for route, body in routes] == [403] * 5
