"""The Chrome hook run for real, with the agent's tabs and tool calls the tab tests share."""

import base64
import json
import re
import shlex
import subprocess
import threading
import time
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.chrome.settings import hook_settings
from applai.database import open_database
from applai.models import Application, Offer
from applai.orchestrator import Actor, move

FORM = "https://jobs.lever.co/brindille-logistique/4f2a-chef-de-quai/apply"


OFFER = "https://brindille-logistique.example.org/offres/chef-de-quai"


OFFER_HOSTS = {"allowed_hosts": ["brindille-logistique.example.org"]}  # listed, without form URL


CHROME = "mcp__claude-in-chrome__"


BLANK_TAB, AGENT_TAB, OTHER_TAB = 101, 102, 103


EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"


Tabs = Sequence[tuple[int, str]]


Done = subprocess.CompletedProcess[str]


class Applai:
    """The real applAI, served on a free port, with one application being filled."""

    def __init__(self, directory: Path):
        directory.mkdir()
        (directory / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
        engine = open_database(directory)
        with Session(engine) as session, session.begin():
            offer = Offer(user_id=1, url=OFFER, title="Chef de quai",
                          company="Brindille Logistique", state="accepted")  # fmt: skip
            session.add(offer)
            session.flush()
            application = Application(user_id=1, offer_id=offer.id, state="answers_checked")
            session.add(application)
            session.flush()
            self.application_id = application.id
        self.engine = engine
        app = create_app(directory, frontend_dir=directory / "none")
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        deadline = time.monotonic() + 10
        while not self.server.started:
            assert self.thread.is_alive() and time.monotonic() < deadline, "applAI did not start"
            time.sleep(0.01)
        port = self.server.servers[0].sockets[0].getsockname()[1]
        self.url = f"http://127.0.0.1:{port}"

    def lock(self, then: str, tab: int = AGENT_TAB) -> None:
        """The extension's report on the agent's tab: /set or /failure."""
        path = f"/api/browser/locks/{self.application_id}{then}"
        assert httpx2.post(self.url + path, json={"tab_id": tab}).status_code == 204

    def locks(self) -> list[dict[str, Any]]:
        return httpx2.get(f"{self.url}/api/browser/locks").json()

    def stored(self) -> tuple[str, str | None]:
        with Session(self.engine) as session:
            application = session.get_one(Application, self.application_id)
            return application.state, application.fill_error

    def validate(self) -> None:
        """Filled, reviewed, checked and validated, as the pipeline and the candidate move it."""
        moves = [("filled", Actor.FILLING), ("reviewed", Actor.REVIEW),
                 ("form_checked", Actor.CANDIDATE), ("validated", Actor.CANDIDATE)]  # fmt: skip
        with Session(self.engine) as session, session.begin():
            application = session.get_one(Application, self.application_id)
            for state, actor in moves:
                move(session, application, state, actor)

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=10)
        self.engine.dispose()


@pytest.fixture
def applai(tmp_path: Path) -> Iterator[Applai]:
    served = Applai(tmp_path / "applai")
    try:
        yield served
    finally:
        served.stop()


class Agent:
    """One filling agent's session: runs each recorded call through the settings' hooks."""

    def __init__(
        self,
        directory: Path,
        applai: Applai,
        form_url: str | None = FORM,
        offer_url: str = OFFER,
        uploads: Sequence[tuple[Path, str]] = (),
    ):
        self.applai = applai
        self.settings_path = hook_settings(
            directory, form_url, offer_url, applai.application_id, applai.url, uploads
        )
        self.settings: dict[str, Any] = json.loads(self.settings_path.read_text())
        self.state_path = directory / "chrome-hook-state.json"

    def edit_state(self, **values: Any) -> None:
        self.state_path.write_text(json.dumps(json.loads(self.state_path.read_text()) | values))

    def hook(self, event: str, tool: str) -> list[str] | None:
        for group in self.settings["hooks"].get(event, []):
            if re.fullmatch(group["matcher"], tool):
                return shlex.split(group["hooks"][0]["command"])
        return None

    def run(self, event: str, tool: str, payload: dict[str, Any]) -> Done:
        command = self.hook(event, tool)
        assert command is not None, f"no {event} hook for {tool}"
        return subprocess.run(
            command,
            input=json.dumps({"hook_event_name": event, "tool_name": tool, **payload}),
            capture_output=True,
            text=True,
            timeout=30,
        )

    def call(
        self,
        name: str,
        tool_input: dict[str, Any] | None = None,
        tabs: Tabs = (),
        response: object = None,
    ) -> Done:
        """Run a tool call's PreToolUse hook, then, when allowed, its PostToolUse hook, which
        gets response, or by default the tab context of tabs."""
        tool, data = CHROME + name, tool_input or {}
        before = self.run("PreToolUse", tool, {"tool_input": data})
        if before.returncode == 0 and self.hook("PostToolUse", tool) is not None:
            answer = {"tool_input": data, "tool_response": response or tab_context(tabs)}
            after = self.run("PostToolUse", tool, answer)
            assert after.returncode == 0, after.stderr
        return before

    def open_tab(self, locked: bool = True) -> None:
        """Open the agent's tab; locked: the extension then reports the lock set."""
        assert allowed(self.call("tabs_context_mcp", {"createIfEmpty": True}, [(BLANK_TAB, "")]))
        assert allowed(
            self.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (AGENT_TAB, "chrome://newtab/")])
        )
        if locked:
            self.applai.lock("/set")


def tab_context(tabs: Tabs) -> list[dict[str, str]]:
    """A recorded Claude in Chrome answer: its tab group as JSON, then as text."""
    listed = [
        {"tabId": i, "title": "Nouvel onglet", "url": url or "about:blank"} for i, url in tabs
    ]
    return [
        {"type": "text", "text": json.dumps({"availableTabs": listed, "tabGroupId": 7})},
        {"type": "text", "text": "\n\nTab Context:\n- Available tabs:\n"},
    ]


def allowed(result: Done) -> bool:
    assert result.returncode in (0, 2), result.stderr
    return result.returncode == 0


PNG = b"\x89PNG\r\n\x1a\n page du formulaire rempli"


SCREENSHOT = {"action": "screenshot", "tabId": AGENT_TAB}


def screenshot(image: bytes, media_type: str = "image/jpeg") -> list[dict[str, str]]:
    """A recorded Claude in Chrome screenshot, as an MCP tool answers: a text, then the image."""
    return [
        {
            "type": "text",
            "text": "Successfully captured screenshot (1280x800, jpeg) - ID: ss_4821tq",
        },
        {"type": "image", "data": base64.b64encode(image).decode(), "mimeType": media_type},
    ]
