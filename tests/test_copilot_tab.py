# pyright: reportPrivateUsage=false
"""Copilot runs form_reader and form_filler in the candidate's tab (ADR 0014, #627)."""

import json
import shlex
import socket
import subprocess
from pathlib import Path
from typing import Any

import chrome_filling as cf
import chrome_hook_agent as ch
import copilot_pages as tc
import httpx2
import pytest
from chrome_hook_agent import applai as applai  # fixture
from chrome_reading import (
    CV,
    EXTENSION,
    FORM_HOSTS,
    NAME,
    Chrome,
    add_application,
    chrome_app,
    chrome_hook,
    form_read,
    get_application,
    served_app,
    wait_until,
)
from chrome_reading import engine as engine  # fixture
from copilot_tab_hook import (
    CLICK,
    NOON,
    TAB,
    TAB2,
    TAB3,
    agent_idle,
    post_to_app,
    run_hook_flow,
    runs_in_tab,
    tab_body,
    working_agent,
)
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from applai.agents import AgentError, FailureKind
from applai.chrome.settings import STATE
from applai.form import form_filler
from applai.form.fill_queue import FORM_FILLER
from applai.texts import form_reader

pytestmark = pytest.mark.usefixtures("profile_with_cv")

EMPLOYER_OFFER = "https://brindille-logistique.example/offres/chef-de-quai"
OFFER_HTML = tc.PAGE.replace("Pivoine Analytics", "Brindille Logistique").replace(
    "</main>", f'<a href="{ch.FORM}">Postuler</a></main>'
)


def lock_agent(
    aid: int, tab: int = TAB, set_: bool = False, group: int | None = None, copilot: bool = True
):
    extra = ({"group_tab_id": group} if group is not None else {}) | (
        {"copilot": True} if copilot else {}
    )
    return {"application_id": aid, "tab_id": tab, "set": set_, **ch.OFFER_HOSTS, **extra}


def test_copilot_hook_posts_group_waits_until_listed_and_holds_to_tab_and_hosts(
    tmp_path: Path, applai: ch.Applai
) -> None:
    agent, blank, other = working_agent(tmp_path / "run", applai), ch.BLANK_TAB, ch.OTHER_TAB
    agent.edit_state(lock_within_s=0.3)
    assert ch.allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, [(blank, "")]))
    assert applai.locks() == [lock_agent(applai.application_id, group=blank)]
    not_listed = agent.call("navigate", {"url": ch.FORM, "tabId": TAB})
    assert not ch.allowed(not_listed) and "tabs_context_mcp" in not_listed.stderr
    for name, inp in (("tabs_close_mcp", {"tabId": blank}), ("tabs_close_mcp", {"tabId": TAB}),
                      ("tabs_create_mcp", {})):  # fmt: skip
        assert not ch.allowed(agent.call(name, inp)), name
    assert str(TAB) in agent.call("tabs_create_mcp").stderr
    assert ch.allowed(agent.call("tabs_context_mcp", {}, [(blank, ""), (other, ch.FORM)]))
    assert not ch.allowed(agent.call("find", {"query": "Postuler", "tabId": TAB}))
    assert not ch.allowed(agent.call("find", {"query": "Postuler", "tabId": other}))
    assert ch.allowed(agent.call("tabs_context_mcp", {}, [(blank, ""), (TAB, ch.OFFER)]))
    for target in (ch.OFFER, ch.FORM):
        assert ch.allowed(agent.call("navigate", {"url": target, "tabId": TAB})), target
    for name, inp in (("navigate", {"url": "https://other.example.org/", "tabId": TAB}),
                      ("find", {"query": "x", "tabId": other}), ("tabs_create_mcp", {}),
                      ("tabs_close_mcp", {"tabId": TAB})):  # fmt: skip
        assert not ch.allowed(agent.call(name, inp)), name
    assert ch.allowed(agent.call("tabs_close_mcp", {"tabId": blank}))
    wait_lock = agent.call("computer", CLICK)
    assert not ch.allowed(wait_lock) and "wait" in wait_lock.stderr
    applai.lock("/set", tab=TAB)
    assert ch.allowed(agent.call("computer", CLICK))


def test_copilot_group_post_retry_validation_and_stop_or_lift_before_listed(
    tmp_path: Path, applai: ch.Applai
) -> None:
    agent, blank, app_id = (
        working_agent(tmp_path / "run", applai),
        ch.BLANK_TAB,
        applai.application_id,
    )
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{free.getsockname()[1]}"
    tool = "mcp__claude-in-chrome__tabs_context_mcp"
    assert ch.allowed(agent.run("PreToolUse", tool, {"tool_input": {"createIfEmpty": True}}))
    agent.edit_state(applai=closed)
    resp = {"availableTabs": [{"tabId": blank, "url": "about:blank"}]}
    assert agent.run("PostToolUse", tool, {"tool_input": {}, "tool_response": resp}).returncode == 0
    assert applai.locks() == [lock_agent(app_id)] and not ch.allowed(
        agent.call("tabs_context_mcp", {})
    )
    agent.edit_state(applai=applai.url, group_within_s=0)  # no extension asks here
    assert ch.allowed(agent.call("tabs_context_mcp", {}, [(blank, "")]))
    assert applai.locks() == [lock_agent(app_id, group=blank)]
    plain_id = add_application(applai.engine, state="answers_checked")
    locks_url = f"{applai.url}/api/browser/locks"
    assert httpx2.post(f"{locks_url}/{plain_id}", json={"tab_id": ch.AGENT_TAB}).status_code == 204
    plain_lock = next(x for x in applai.locks() if x["application_id"] == plain_id)
    assert plain_lock == lock_agent(plain_id, ch.AGENT_TAB, copilot=False) | FORM_HOSTS
    for suffix, body, headers, code in (
        (f"{plain_id}/group", {"tab_id": blank}, None, 409),
        ("9999/group", {"tab_id": blank}, None, 404),
        (f"{app_id}/group", {"tab_id": -1}, None, 422),
        (f"{app_id}/group", {"tab_id": blank}, {"Origin": "https://jobs.example.org"}, 403),
    ):
        assert httpx2.post(f"{locks_url}/{suffix}", json=body, headers=headers).status_code == code
    applai.lock("/failure", tab=TAB)
    assert all(x["application_id"] != app_id for x in applai.locks())
    for name, payload in (("navigate", {"url": ch.FORM, "tabId": TAB}),
                          ("computer", CLICK), ("tabs_context_mcp", {})):  # fmt: skip
        stopped = agent.call(name, payload)
        assert stopped.returncode == 0 and json.loads(stopped.stdout)["continue"] is False
    lifted = working_agent(
        tmp_path / "lifted", applai, add_application(applai.engine, state="validated")
    )
    lifted.edit_state(posted=True)
    refused = lifted.call("navigate", {"url": ch.FORM, "tabId": TAB})
    assert not ch.allowed(refused) and "final validation" in refused.stderr


def test_copilot_reader_filler_and_retry_use_candidates_tab_and_keep_lock_set(
    tmp_path: Path, engine: Engine
) -> None:
    def during(settings: Path) -> None:
        first = len(backend.hooks) == 1
        run_hook_flow(settings, url, TAB, ch.BLANK_TAB if first else 111, not first)

    backend = Chrome(form_read(NAME, CV), cf.filled_result(), during=during)
    app = chrome_app(tmp_path, backend, clock=lambda: NOON, pages={EMPLOYER_OFFER: OFFER_HTML})
    with served_app(app) as url:
        body = tab_body(EMPLOYER_OFFER, OFFER_HTML)
        aid = post_to_app(url, "/api/browser/copilot", body, True).json()["application_id"]
        got = lambda: get_application(engine, aid)  # noqa: E731
        wait_until(lambda: got().state == "answers_checked" and got().fill_plan is not None)
        lock_after_read = got().lock_set_at
        httpx2.get(f"{url}/api/browser/locks", headers=EXTENSION)
        wait_until(lambda: got().state == "filled")
        locks = httpx2.get(f"{url}/api/browser/locks", headers=EXTENSION).json()
    assert [json.loads(s.input)["tab_id"] for s in runs_in_tab(backend)] == [TAB, TAB]
    for prompt in (form_reader.SYSTEM_PROMPT, form_filler.SYSTEM_PROMPT):
        flat = " ".join(prompt.split())
        assert "tab_id" in flat and "never call tabs_create_mcp" in flat
        assert "not in the group" in flat
    assert [h["state"]["hosts"] for h in backend.hooks] == [
        ["brindille-logistique.example", "jobs.lever.co"]] * 2  # fmt: skip
    assert got().lock_set_at == lock_after_read is not None
    assert locks[0]["tab_id"] == TAB and locks[0]["set"] is True
    retry_b = Chrome(AgentError("form_reader", FailureKind.TIMEOUT), form_read(NAME))
    with TestClient(chrome_app(tmp_path, retry_b, clock=lambda: NOON),
                    base_url="http://127.0.0.1") as c:  # fmt: skip
        rid = c.post("/api/browser/copilot", json=tab_body(), headers=EXTENSION).json()
        assert c.post(f"/api/applications/{rid['application_id']}/retry-capture").status_code == 202
    assert [json.loads(s.input)["tab_id"] for s in retry_b.specs] == [TAB, TAB]
    assert [h["state"]["tab"] for h in retry_b.hooks] == [TAB, TAB]


def test_copilot_tab_closed_during_capture_and_fill_stops_refuses_retries_and_reopen_resumes(
    tmp_path: Path, engine: Engine
) -> None:
    stopped: list[dict[str, Any]] = []

    def during(settings: Path) -> None:
        run = len(backend.hooks)
        if run in (1, 3):
            tab = TAB if run == 1 else TAB2
            aid = int(json.loads((settings.parent / STATE).read_text())["application_id"])
            chrome_hook(settings, "PreToolUse", "tabs_context_mcp")
            fail = post_to_app(url, f"/api/browser/locks/{aid}/failure", {"tab_id": tab})
            assert fail.status_code == 204
            if run == 1:
                hooks = json.loads(settings.read_text())["hooks"]["PreToolUse"][0]["hooks"]
                inp = json.dumps({"hook_event_name": "PreToolUse",
                                  "tool_name": "mcp__claude-in-chrome__navigate",
                                  "tool_input": {"url": tc.URL, "tabId": TAB}})  # fmt: skip
                done = subprocess.run(shlex.split(hooks[0]["command"]), input=inp, text=True,
                                      capture_output=True)  # fmt: skip
                stopped.append(json.loads(done.stdout))
        else:
            run_hook_flow(settings, url, TAB2 if run == 2 else TAB3, ch.BLANK_TAB, shot=run == 4)

    backend = Chrome(form_read(NAME, CV), form_read(NAME, CV),
                        cf.filled_result(), cf.filled_result(), during=during)  # fmt: skip
    app = chrome_app(tmp_path, backend, clock=lambda: NOON)
    with served_app(app) as url:
        aid = post_to_app(url, "/api/browser/copilot", tab_body(), True).json()["application_id"]
        got = lambda: get_application(engine, aid)  # noqa: E731
        wait_until(lambda: got().copilot_tab_id is None and agent_idle(app, form_reader.AGENT, aid))
        cap_c = got()
        row = next(r for r in httpx2.get(f"{url}/api/applications").json()["in_progress"]
                   if r["id"] == aid)  # fmt: skip
        r_cap = post_to_app(url, f"/api/applications/{aid}/retry-capture")
        res_cap = post_to_app(url, f"/api/applications/{aid}/resume-capture")
        b2, b3 = tab_body(tab_id=TAB2), tab_body(tab_id=TAB3)
        with app.state.watch.runner.lock(form_reader.AGENT, application_id=aid):
            busy_cap = post_to_app(url, "/api/browser/copilot", b2, True)
        reopen_cap = post_to_app(url, "/api/browser/copilot", b2, True)
        wait_until(lambda: got().state == "answers_checked" and got().fill_plan is not None)
        second_cap = post_to_app(url, "/api/browser/copilot", b2, True)
        httpx2.get(f"{url}/api/browser/locks", headers=EXTENSION)
        wait_until(lambda: got().copilot_tab_id is None and agent_idle(app, FORM_FILLER, aid))
        fill_c = got()
        httpx2.get(f"{url}/api/browser/locks", headers=EXTENSION)
        runs_after, r_fill = len(backend.hooks), post_to_app(url, f"/api/applications/{aid}/fill")
        with app.state.watch.runner.lock(FORM_FILLER, application_id=aid):
            busy_fill = post_to_app(url, "/api/browser/copilot", b3, True)
        reopen_fill = post_to_app(url, "/api/browser/copilot", b3, True)
        wait_until(lambda: got().fill_error is None and got().fill_plan is not None)
        httpx2.get(f"{url}/api/browser/locks", headers=EXTENSION)
        wait_until(lambda: got().state == "filled")
        assert (
            post_to_app(url, f"/api/browser/locks/{aid}/failure", {"tab_id": TAB3}).status_code
            == 204
        )
        refill = post_to_app(url, f"/api/applications/{aid}/fill-again")

    assert stopped and stopped[0]["continue"] is False
    assert (cap_c.state, cap_c.form_fields, cap_c.copilot_tab_id) == ("created", None, None)
    assert (cap_c.form_agent_error, cap_c.fill_error, row["form_agent_error"]) == (
        "form_agent_failed", "fill_lock_failed", "form_agent_failed")  # fmt: skip
    assert (fill_c.state, fill_c.filled_fields, fill_c.copilot_tab_id, fill_c.fill_error) == (
        "answers_checked", None, None, "fill_lock_failed")  # fmt: skip
    assert (runs_after, r_cap.status_code, res_cap.status_code, busy_cap.status_code) == (
        3, 409, 409, 409)  # fmt: skip
    assert (reopen_cap.status_code, second_cap.status_code, refill.status_code) == (202, 202, 409)
    assert (r_fill.status_code, busy_fill.status_code, reopen_fill.status_code) == (409, 409, 202)
    assert all("Remplir" in r.json()["detail"] for r in (r_cap, res_cap, r_fill, refill))
    assert "Remplir avec applAI" in r_cap.json()["detail"]
    assert [json.loads(s.input)["tab_id"] for s in runs_in_tab(backend)] == [TAB, TAB2, TAB2, TAB3]
    assert got().state == "filled"
