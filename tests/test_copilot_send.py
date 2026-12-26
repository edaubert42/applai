"""Copilot's send (ADR 0014): page reads, send confirmation, corrections, autonomy labels,
unconfirmed sends, « Je finis à la main », locks and Notion write-back."""

from typing import Any

import pytest
from copilot_sending import (
    EXT,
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

from applai.app import create_app
from applai.form.fill_queue import FORM_FILLER
from applai.models import Application, Label, SendCorrection, StateChange

HOSTS = {"allowed_hosts": ["jobs.example.org"]}  # a lock on URL's site, listed


def _status(client: TestClient, url: str) -> dict[str, Any]:
    return client.get("/api/browser/copilot", params={"url": url}).json()


def test_multi_page_reads_replace_same_page_keep_others_and_record_labels(env: Env):
    _, engine, _, client, _ = env
    (app_id, _), edited = sending_app(engine), "Je suis ravie par Brightlake."
    p1 = [PAGE1[0], {"label": "Ville", "value": "Lyon 3e"}, PAGE1[2]]
    p2 = [{"label": "Pourquoi Brightlake ?", "value": edited}, PAGE2[1]]
    assert [copilot_post(client, app_id, r, b) for r, b in [
        ("fields", {"fields": PAGE1}), ("fields", {"fields": p1}),
        ("fields", {"fields": p2}), ("sent", {}),
    ]] == [204] * 4  # fmt: skip
    rev = review_of(client, app_id)
    assert (rev["state"], rev["send_read_error"], client.get("/api/browser/locks").json()) == (
        "sent", None, [])  # fmt: skip
    assert rev["send_corrections"] == [
        {"label": "Ville", "filled": "Lyon", "sent": "Lyon 3e"},
        {"label": "Pourquoi Brightlake ?", "filled": WHY, "sent": edited},
    ]
    assert autonomy_levels(client) == {"offer": (0, 0), "answers": (2, 1), "form": (0, 0),
                               "application": (1, 1)}  # fmt: skip
    assert client.get("/api/control").json()["answer_changes"] == [
        {"before": "passionnée", "after": "ravie", "count": 1}]  # fmt: skip
    with Session(engine) as s:
        q = select(StateChange.from_state, StateChange.to_state, StateChange.actor)
        assert list(s.execute(q.where(StateChange.application_id == app_id))) == [
            ("filled", "sent", "candidate")]  # fmt: skip


def test_clean_send_counts_clean_writes_notion_once_and_is_idempotent(env: Env):
    _, engine, _, client, written = env
    app_id, url = sending_app(engine)
    assert (copilot_post(client, app_id, "sent", {"fields": [*PAGE1, *PAGE2]}),
            copilot_post(client, app_id, "sent", {"fields": []}),
            copilot_post(client, app_id, "sent-by-hand"),
            copilot_post(client, app_id, "fields", {"fields": PAGE1})
            ) == (204, 204, 204, 409)  # fmt: skip
    st = _status(client, url)
    assert (written, st["state"], st["send_unconfirmed"], st["fill_error"], st["by_hand"],
            st["send_read_error"]) == ([app_id], "sent", False, None, False, None)  # fmt: skip
    assert (autonomy_levels(client)["answers"], autonomy_levels(client)["application"]) == (
        (2, 0),
        (1, 0),
    )
    with Session(engine) as s:
        assert [s.scalar(select(func.count()).select_from(m))
                for m in (StateChange, SendCorrection, Label)] == [1, 0, 4]  # fmt: skip


@pytest.mark.parametrize("body", [
    None, {}, {"read_error": True}, {"fields": [], "read_error": True},
    {"fields": [{"label": "Ville", "value": "x" * 20_001}]},
])  # fmt: skip
def test_send_without_valid_fields_records_send_not_read_and_no_labels(env: Env, body: Any):
    _, engine, _, client, _ = env
    app_id, url = sending_app(engine)
    assert copilot_post(client, app_id, "sent", body) == 204
    rev = review_of(client, app_id)
    assert (_status(client, url)["send_read_error"], rev["state"], rev["send_read_error"],
            rev["send_corrections"]) == ("send_not_read", "sent", "send_not_read", [])  # fmt: skip
    assert (autonomy_levels(client)["answers"], autonomy_levels(client)["application"]) == (
        (0, 0),
        (0, 0),
    )


def test_unconfirmed_sets_flag_and_sent_by_hand_finishes_with_stored_fields(env: Env):
    _, engine, _, client, written = env
    app_id, url = sending_app(engine)
    changed = [PAGE1[0], {"label": "Ville", "value": "Villeurbanne"}, PAGE1[2], *PAGE2]
    assert copilot_post(client, app_id, "unconfirmed", {"fields": changed}) == 204
    before = _status(client, url)
    assert (copilot_post(client, app_id, "sent-by-hand"),
            copilot_post(client, app_id, "unconfirmed", {"fields": PAGE1})
            ) == (204, 204)  # fmt: skip
    after = _status(client, url)
    assert (before["state"], before["send_unconfirmed"], written, after["state"],
            after["send_unconfirmed"]) == ("filled", True, [app_id], "sent", False)  # fmt: skip
    assert review_of(client, app_id)["send_corrections"] == [
        {"label": "Ville", "filled": "Lyon", "sent": "Villeurbanne"}]  # fmt: skip
    assert (autonomy_levels(client)["answers"], autonomy_levels(client)["application"]) == (
        (2, 0),
        (1, 1),
    )


@pytest.mark.parametrize("route", ["sent", "unconfirmed"])
def test_failed_read_on_the_last_page_records_no_correction(env: Env, route: str):
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine)
    changed = [PAGE1[0], {"label": "Ville", "value": "Villeurbanne"}, PAGE1[2]]
    assert (
        copilot_post(client, app_id, "fields", {"fields": changed}) == 204
    )  # page 1 read at « Suivant »
    assert copilot_post(client, app_id, route, {"read_error": True}) == 204  # page 2 read failed
    if route == "unconfirmed":
        assert copilot_post(client, app_id, "sent-by-hand") == 204
    rev = review_of(client, app_id)
    assert (rev["state"], rev["send_read_error"], rev["send_corrections"]) == (
        "sent", "send_not_read", [])  # fmt: skip
    assert (autonomy_levels(client)["answers"], autonomy_levels(client)["application"]) == (
        (0, 0),
        (0, 0),
    )


def test_failed_read_then_send_read_again_keeps_page_one_and_records_only_real_corrections(
    env: Env,
):
    _, engine, _, client, _ = env
    app_id, url = sending_app(engine)
    changed = [PAGE1[0], {"label": "Ville", "value": "Villeurbanne"}, PAGE1[2]]
    assert (
        copilot_post(client, app_id, "fields", {"fields": changed}) == 204
    )  # page 1 read at « Suivant »
    assert (
        copilot_post(client, app_id, "unconfirmed", {"read_error": True}) == 204
    )  # page 2 read failed
    assert _status(client, url)["send_read_error"] == "send_not_read"
    assert copilot_post(client, app_id, "sent", {"fields": PAGE2}) == 204  # send again, page 2 read
    rev = review_of(client, app_id)
    assert (rev["state"], rev["send_read_error"], rev["send_corrections"]) == (
        "sent", None, [{"label": "Ville", "filled": "Lyon", "sent": "Villeurbanne"}])  # fmt: skip
    assert (autonomy_levels(client)["answers"], autonomy_levels(client)["application"]) == (
        (2, 0),
        (1, 1),
    )


def _labels(engine: Engine, app_id: int) -> list[tuple[Any, ...]]:
    query = select(Label.level, Label.decision, Label.correction).order_by(Label.id)
    with Session(engine) as session:
        return [tuple(row) for row in session.execute(query.where(Label.application_id == app_id))]


NO_FIELD: dict[str, Any] = {"fields": []}  # a page whose fields the read does not see (#1416)


@pytest.mark.parametrize(
    "posts",
    [
        [("sent", NO_FIELD)],
        [("fields", NO_FIELD), ("sent", NO_FIELD)],
        [("fields", NO_FIELD), ("sent", None)],
        [("unconfirmed", NO_FIELD), ("sent-by-hand", None)],
    ],
)
def test_a_send_no_page_read_of_which_lists_a_field_is_not_read_and_adds_the_sent_label_only(
    env: Env, posts: list[tuple[str, Any]]
):
    _, engine, _, client, _ = env
    app_id, url = sending_app(engine)
    # The last post again: recorded once.
    assert {copilot_post(client, app_id, route, body) for route, body in [*posts, posts[-1]]} == {
        204
    }
    rev = review_of(client, app_id)
    assert (
        _status(client, url)["send_read_error"],
        rev["state"],
        rev["send_read_error"],
        rev["send_corrections"],
    ) == ("send_not_read", "sent", "send_not_read", [])
    assert _labels(engine, app_id) == [("application", "sent", False)]


def test_a_read_that_lists_no_field_then_one_that_lists_them_is_read(env: Env):
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine)
    assert copilot_post(client, app_id, "unconfirmed", NO_FIELD) == 204
    assert copilot_post(client, app_id, "sent", {"fields": [*PAGE1, *PAGE2]}) == 204
    rev = review_of(client, app_id)
    assert (rev["state"], rev["send_read_error"], rev["send_corrections"]) == ("sent", None, [])
    assert autonomy_levels(client)["application"] == (1, 0)


def test_two_pages_only_the_last_listing_no_field_are_compared_as_read(env: Env):
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine)
    assert copilot_post(client, app_id, "fields", {"fields": PAGE1}) == 204
    assert copilot_post(client, app_id, "sent", NO_FIELD) == 204
    rev = review_of(client, app_id)
    assert (rev["state"], rev["send_read_error"]) == ("sent", None)
    assert [(c["label"], c["sent"]) for c in rev["send_corrections"]] == [
        ("Pourquoi Brightlake ?", None),
        ("Poste", None),
    ]
    assert (autonomy_levels(client)["answers"], autonomy_levels(client)["application"]) == (
        (2, 2),
        (1, 1),
    )


def test_a_read_that_lists_no_field_of_a_form_filled_by_hand_misses_nothing(env: Env):
    _, engine, _, client, _ = env
    app_id, _ = sending_app(engine, "answers_checked", fill_error="fill_agent_failed")
    assert copilot_post(client, app_id, "by-hand") == 204
    assert copilot_post(client, app_id, "sent", NO_FIELD) == 204
    rev = review_of(client, app_id)
    assert (rev["state"], rev["send_read_error"], rev["send_corrections"]) == ("sent", None, [])
    assert _labels(engine, app_id) == [
        ("application", "sent", False),
        ("application", "validated", True),
    ]


def test_by_hand_unlocks_send_retry_relocks_and_send_counts_only_application(env: Env):
    _, engine, watch, client, _ = env
    app_id, url = sending_app(engine, "answers_checked", fill_error="fill_agent_failed")
    locked = [{"application_id": app_id, "tab_id": 812, "set": True, **HOSTS, "copilot": True}]
    assert (client.get("/api/browser/locks").json(), copilot_post(client, app_id, "sent", {})) == (
        locked, 409)  # fmt: skip
    with watch.runner.lock(FORM_FILLER, application_id=app_id):
        assert copilot_post(client, app_id, "by-hand") == 409
    assert (_status(client, url)["by_hand"], copilot_post(client, app_id, "by-hand")) == (
        False,
        204,
    )
    st = _status(client, url)
    assert (st["by_hand"], st["fill_error"], client.get("/api/browser/locks").json()) == (
        True, "fill_agent_failed", [{**locked[0], "send": "candidate"}])  # fmt: skip
    retry = client.post(f"/api/applications/{app_id}/fill", headers={"Origin": "http://127.0.0.1"})
    assert (retry.status_code, _status(client, url)["by_hand"],
            client.get("/api/browser/locks").json()) == (202, False, locked)  # fmt: skip
    with Session(engine) as session, session.begin():
        session.get_one(Application, app_id).fill_error = "fill_agent_timeout"
    assert (copilot_post(client, app_id, "by-hand"),
            copilot_post(client, app_id, "sent", {"fields": [*PAGE1, *PAGE2]})
            ) == (204, 204)  # fmt: skip
    assert (client.get("/api/browser/locks").json(),
            review_of(client, app_id)["send_corrections"]) == ([], [])  # fmt: skip
    assert (autonomy_levels(client)["answers"], autonomy_levels(client)["application"]) == (
        (0, 0),
        (1, 1),
    )


def test_a_copilot_lock_is_listed_as_such_and_once_sent_ends_on_its_form_and_offer_hosts(
    env: Env,
):
    _, engine, _, client, _ = env
    app_id = sending_app(engine, form_url="https://apply.example.org/brightlake/7")[0]
    hosts = ["apply.example.org", "jobs.example.org"]  # the tab may show either: it is closed
    assert client.get("/api/browser/locks").json() == [
        {"application_id": app_id, "tab_id": 812, "set": True, "send": "candidate",
         "allowed_hosts": hosts, "copilot": True},
    ]  # fmt: skip
    assert copilot_post(client, app_id, "sent", {}) == 204
    assert client.get(f"/api/browser/locks/{app_id}").json() == {
        "status": "lifted", "tab_id": None, "ended": True, "hosts": hosts,
    }  # fmt: skip


def test_locks_and_refusals_for_non_copilot_wrong_states_foreign_origin_and_demo(env: Env):
    tmp_path, engine, _, client, _ = env
    plain = sending_app(engine, copilot=False, lock_tab=101)[0]
    created, dropped = (
        sending_app(engine, "created", lock_tab=None)[0],
        sending_app(engine, "dropped")[0],
    )
    checked = sending_app(engine, "answers_checked", lock_tab=102)[0]
    foreign, ready = sending_app(engine, user_id=2)[0], sending_app(engine, lock_tab=103)[0]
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
        assert [copilot_post(client, i, route, body) for i in (plain, dropped, foreign, 999)] == [
            409, 409, 404, 404]  # fmt: skip
        assert (
            copilot_post(client, ready, route, body, headers={"Origin": "https://example.org"})
            == 403
        )
    for route, body in routes[1:]:
        assert [copilot_post(client, i, route, body) for i in (created, checked)] == [409, 409]
    assert (copilot_post(client, ready, "by-hand"), copilot_post(client, ready, "fields", {})) == (
        409,
        422,
    )
    with TestClient(create_app(tmp_path, frontend_dir=tmp_path / "none", demo=True),
                    base_url="http://127.0.0.1", headers=EXT) as demo_client:  # fmt: skip
        assert [copilot_post(demo_client, ready, route, body) for route, body in routes] == [
            403
        ] * 5
