"""The agent's tab and the hook that guards it, run through the copilot."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import chrome_filling as cf
import chrome_hook_agent as ch
import copilot_pages as tc
import httpx2
from chrome_hook_agent import applai as applai
from chrome_reading import EXTENSION, chrome_call, chrome_hook
from sqlalchemy.orm import Session

from applai.agents import AlreadyRunning
from applai.chrome.settings import STATE, hook_settings
from applai.models import Application

TAB, TAB2, TAB3 = 812, 900, 901


NOON = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)


CLICK = {"action": "left_click", "coordinate": [640, 410], "tabId": TAB}


def tab_body(url: str = tc.URL, html: str = tc.PAGE, tab_id: int = TAB) -> dict[str, Any]:
    return {"url": url, "html": html, "tab_id": tab_id, "language": "fr", "photo": "auto"}


def working_agent(directory: Path, applai: ch.Applai, app_id: int | None = None, tab: int = TAB):
    aid = app_id or applai.application_id
    with Session(applai.engine) as session, session.begin():
        app = session.get_one(Application, aid)
        app.copilot_at, app.copilot_tab_id = NOON.replace(tzinfo=None), tab
    agent = ch.Agent(directory, applai, form_url=ch.FORM, offer_url=ch.OFFER)
    agent.settings_path = hook_settings(directory, ch.FORM, ch.OFFER, aid, applai.url,
                                        copilot_tab_id=tab)  # fmt: skip
    agent.settings = json.loads(agent.settings_path.read_text())
    return agent


def agent_idle(app: Any, agent: str, app_id: int) -> bool:
    try:
        app.state.watch.runner.lock(agent, application_id=app_id).release()
    except AlreadyRunning:
        return False
    return True


def runs_in_tab(backend: Any) -> list[Any]:
    """The runs of the agents that work in the tab: Review after a fill reads no tab."""
    return [spec for spec in backend.specs if spec.name != "review"]


def post_to_app(url: str, path: str, body: dict[str, Any] | None = None, ext: bool = False) -> Any:
    return httpx2.post(f"{url}{path}", json=body, headers=EXTENSION if ext else None)


def run_hook_flow(settings: Path, url: str, tab: int, blank: int, shot: bool = False) -> None:
    aid = int(json.loads((settings.parent / STATE).read_text())["application_id"])
    chrome_hook(settings, "PreToolUse", "tabs_context_mcp")
    chrome_hook(settings, "PostToolUse", "tabs_context_mcp",
             {"availableTabs": [{"tabId": blank, "url": "about:blank"}]})  # fmt: skip
    if httpx2.get(f"{url}/api/browser/locks/{aid}").json()["status"] != "set":
        body = {"tab_id": tab, "working": True}  # as the extension says while an agent works there
        assert post_to_app(url, f"/api/browser/locks/{aid}/set", body).status_code == 204
    httpx2.get(f"{url}/api/browser/locks", headers=EXTENSION)  # it moves the tab into the group
    chrome_hook(settings, "PreToolUse", "tabs_context_mcp")
    tabs = [{"tabId": blank, "url": "about:blank"}, {"tabId": tab, "url": ch.FORM}]
    chrome_hook(settings, "PostToolUse", "tabs_context_mcp", {"availableTabs": tabs})
    assert chrome_call(settings, "PreToolUse", "tabs_create_mcp") == 2
    assert chrome_call(settings, "PreToolUse", "find", tabId=tab, query="Nom") == 0
    if shot:
        cf.take_screenshots(settings, tab=tab)
