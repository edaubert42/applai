"""What the tests of the form_filler in Chrome share: the filled form, the hook's calls, the tab
the agent opens and the app's routes that start the agent. The real app and hook; the models are
mocked."""

import base64
import json
import shlex
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any

from chrome_reading import CV, EXTENSION, FORM, NAME, OFFER, Chrome, add_application, chrome_app
from fake_microsoft import FakeMicrosoft, mailbox_watch
from fastapi.testclient import TestClient
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, Usage
from applai.chrome.settings import STATE
from applai.form import form_filler
from applai.models import Application
from applai.pipeline.review import review_in_background

ADDRESS = "http://127.0.0.1:9"  # nothing answers: the hook's post of its tab fails, and is retried

CV_NAME, TAB = "CV_Jeanne_Dupont.pdf", 102
PNG, LAST = b"\x89PNG\r\n\x1a\nfirst", b"\xff\xd8\xfflast"  # Claude in Chrome's may be JPEG
FILLED = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
          {"field": 1, "value": None, "file": [CV_NAME], "unfilled": None}]  # fmt: skip
REPOSITORY = Path(__file__).parents[1]
LOCALES = REPOSITORY / "frontend" / "src" / "locales"


def checked_application(
    engine: Engine, offer_url: str = OFFER, read: bool = True, **values: Any
) -> int:
    """An application whose answers are checked, its form read in Chrome unless read is False."""
    at = datetime.now(UTC).replace(tzinfo=None) if read else None
    return add_application(engine, offer_url, state="answers_checked", form_fields=[NAME, CV],
                        read_in_chrome_at=at, **values)  # fmt: skip


def filled_result(error: str | None = None) -> AgentResult:
    usage = Usage(model="claude-sonnet-5-5", duration_ms=95000, cost_usd=0.61)
    output = {"fields": [] if error else FILLED, "error": error, "unread_fields": []}
    return AgentResult(output=output, usage=usage)


def run_hook(settings: Path, event: str, tool: str, tool_input: Any = None, response: Any = None):
    """Claude Code running the settings' hook on one Claude in Chrome call, which passes."""
    hooks = json.loads(settings.read_text())["hooks"][event][0]["hooks"]
    call: dict[str, Any] = {"hook_event_name": event, "tool_name": f"mcp__claude-in-chrome__{tool}",
                            "tool_input": tool_input or {}, "tool_response": response}  # fmt: skip
    done = subprocess.run(shlex.split(hooks[0]["command"]), input=json.dumps(call), text=True,
                          capture_output=True)  # fmt: skip
    assert done.returncode == 0, done.stderr


def path_refused(settings: Path, path: str) -> bool:
    """Whether the settings' hook refuses the agent's upload of the file at path in its tab for
    its path. Nothing answers at ADDRESS: a path it lets through is refused for the tab's lock."""
    hooks = json.loads(settings.read_text())["hooks"]["PreToolUse"][0]["hooks"]
    call = {"hook_event_name": "PreToolUse", "tool_name": "mcp__claude-in-chrome__file_upload",
            "tool_input": {"paths": [path], "ref": "ref_7", "tabId": TAB}}  # fmt: skip
    done = subprocess.run(shlex.split(hooks[0]["command"]), input=json.dumps(call), text=True,
                          capture_output=True)  # fmt: skip
    assert done.returncode == 2, done.stderr
    return "with the paths you were given" in done.stderr


def open_its_tab(settings: Path) -> None:
    """The agent opens its tab, TAB, and the hook records it."""
    listed = [{"tabId": 101, "url": "chrome://newtab/"}]
    run_hook(settings, "PreToolUse", "tabs_context_mcp")
    run_hook(settings, "PostToolUse", "tabs_context_mcp", response={"availableTabs": listed})
    run_hook(settings, "PreToolUse", "tabs_create_mcp")
    listed.append({"tabId": TAB, "url": "about:blank"})
    run_hook(settings, "PostToolUse", "tabs_create_mcp", response={"availableTabs": listed})


def take_screenshots(settings: Path, tab: int = TAB) -> None:
    """The agent takes two screenshots in its tab; the hook keeps them."""
    for image, mime in ((PNG, "image/png"), (LAST, "image/jpeg")):
        shot = [{"type": "image", "data": base64.b64encode(image).decode(), "mimeType": mime}]
        run_hook(settings, "PostToolUse", "computer", {"action": "screenshot", "tabId": tab}, shot)


def opens_its_tab(engine: Engine, lock: str = "set") -> Callable[[Path], None]:
    """The agent opens its tab, the hook records it, the extension locks it (set), not yet
    (pending) or fails to (failed, as applai.api.browser.lock_failed records it), and the agent
    takes two screenshots there."""

    def during(settings: Path) -> None:
        state = json.loads((settings.parent / STATE).read_text())
        if state.get("copilot"):
            tab = state["tab"]
            run_hook(settings, "PostToolUse", "tabs_context_mcp",
                  response={"availableTabs": [{"tabId": tab, "url": FORM}]})  # fmt: skip
        else:
            open_its_tab(settings)
            tab = TAB
        with Session(engine) as session, session.begin():  # as the hook and the extension post it
            now = datetime.now(UTC).replace(tzinfo=None) if lock == "set" else None
            session.execute(update(Application).values(
                lock_tab=None if lock == "failed" else tab, lock_set_at=now,
                fill_error="fill_lock_failed" if lock == "failed" else None))  # fmt: skip
        take_screenshots(settings, tab=tab)

    return during


def filled_in_chrome(
    engine: Engine, data_dir: Path, application_id: int, fields: list[dict[str, Any]],
    *reviews: AgentResult | Exception,
) -> Chrome:  # fmt: skip
    """The form_filler fills the planned application in a tab it opens, as the extension's ask
    starts it, and returns its models; each of reviews answers one Review run after it. The
    candidate's mailbox is empty."""
    with Session(engine) as session, session.begin():
        session.get_one(Application, application_id).read_in_chrome_at = datetime.now(UTC).replace(
            tzinfo=None)  # fmt: skip
    usage = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
    complete = [{"value": None, "file": None, "unfilled": None, **f} for f in fields]
    output = {"fields": complete, "error": None, "unread_fields": []}
    filled = AgentResult(output=output, usage=usage)
    backend = Chrome(filled, *reviews, during=opens_its_tab(engine))
    runner = AgentRunner(backend)
    review = partial(review_in_background, watch=mailbox_watch(data_dir, runner))
    form_filler.fill_in_chrome(engine, data_dir, runner, application_id, ADDRESS,
                               runner.lock(form_filler.AGENT, application_id=application_id),
                               lambda: datetime.now(UTC), review)  # fmt: skip
    return backend


def fill_client(
    tmp_path: Path,
    backend: Chrome,
    address: str | None = ADDRESS,
    microsoft: FakeMicrosoft | None = None,
) -> TestClient:
    app = chrome_app(tmp_path, backend, address, microsoft=microsoft)
    return TestClient(app, base_url="http://127.0.0.1")


def ask_for_fills(client: TestClient) -> list[dict[str, Any]]:
    """The extension's ask for the tabs to lock, each minute and before each send: it starts
    the form_filler."""
    return client.get("/api/browser/locks", headers=EXTENSION).json()


def plan_fill(client: TestClient, application_id: int) -> int:
    """« Réessayer »: plan the fill again, as after a failure."""
    return client.post(f"/api/applications/{application_id}/fill").status_code


NOW = datetime.now(UTC).replace(tzinfo=None)


def append_setting(tmp_path: Path, line: str) -> None:
    with (tmp_path / "settings.yaml").open("a") as settings:
        settings.write(line)


USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)


def validate_and_authorize(client: TestClient, application_id: int):
    """« Tout est bon, envoyer » on the screen of a reviewed form."""
    return client.post(
        f"/api/applications/{application_id}/validate-and-authorize", json={"state": "reviewed"}
    )
