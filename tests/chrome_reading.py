"""What the tests of the form_reader in Chrome share: the real app served with the models mocked,
the fake Chrome backend, the hook's calls, the tab the agent opens, and the form's fixtures."""

import json
import shlex
import subprocess
import threading
import time
from collections.abc import Callable, Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
import uvicorn
from fake_microsoft import FakeMicrosoft, mailbox_watch
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    Backend,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.app import create_app
from applai.models import Application, Offer
from applai.watch.scan import Clock, Watch, local_now

EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://careers.brightlake.example/jobs/data-engineer/apply"
FORM_HOSTS = {"allowed_hosts": ["careers.brightlake.example"]}  # a lock on FORM, listed
OFFER = "https://jobs.example.org/brightlake/42"
LINKEDIN = "https://www.linkedin.com/jobs/view/4012345678/"
ADDRESS = "http://127.0.0.1:8000"
Field = dict[str, Any]
NAME: Field = {"label": "Nom complet", "type": "text", "required": True, "options": []}
CV: Field = {"label": "CV", "type": "file", "required": True, "options": []}
WHY: Field = {"label": "Pourquoi nous ?", "type": "textarea", "required": False, "options": []}

DOWN = "La page de l'offre renvoie une erreur"


def form_read(
    *fields: dict[str, Any], error: str | None = None, reason: str | None = DOWN
) -> AgentResult:
    usage = Usage(model="claude-sonnet-5-5", duration_ms=61000, cost_usd=0.42)
    paged = [{"page": 1, **field} for field in fields]
    output = {"fields": paged, "error": error, "reason": reason if error else None}
    return AgentResult(output=output, usage=usage)


def _cli_refuses(schema: dict[str, Any]) -> bool:
    """Whether `claude -p` exits before any model call: an enum is empty or has an item twice."""
    enums = list[Any]()
    json.loads(json.dumps(schema), object_hook=lambda node: enums.append(node.get("enum")))
    return any(e is not None and (not e or len(set(e)) < len(e)) for e in enums)


class Chrome(FakeBackend):
    """The models: each run in Chrome keeps the hook's settings and state it was given. A run
    whose schema the CLI refuses fails."""

    def __init__(
        self, *results: AgentResult | Exception, during: Callable[[Path], None] | None = None
    ):
        super().__init__(results)
        self.during, self.hooks = during, list[dict[str, Any]]()

    def run(self, spec: AgentSpec) -> AgentResult:
        if _cli_refuses(spec.json_schema):
            raise AgentError(spec.name, FailureKind.UNKNOWN, "code 1")
        return super().run(spec)

    def run_in_chrome(
        self, spec: AgentSpec, settings: Path, cwd: Path | None = None
    ) -> AgentResult:
        state = json.loads((settings.parent / "chrome-hook-state.json").read_text())
        files = None if cwd is None else sorted(  # what its Read tool may read
            str(f.relative_to(cwd)) for f in cwd.rglob("*") if not f.is_dir())  # fmt: skip
        self.hooks.append({"settings": json.loads(settings.read_text()), "state": state,
                           "cwd": cwd, "readable": files})  # fmt: skip
        if self.during is not None:
            self.during(settings)
        return super().run_in_chrome(spec, settings, cwd)


@pytest.fixture
def engine(scanned_engine: Engine) -> Engine:
    return scanned_engine


def chrome_app(
    tmp_path: Path,
    backend: Backend,
    address: str | None = ADDRESS,
    clock: Clock = local_now,
    pages: dict[str, str] | None = None,
    microsoft: FakeMicrosoft | None = None,
) -> Any:
    """The real app; pages: the HTML each URL of the network answers, any other a 404. Signed in to
    microsoft's mailbox when given, which is then the whole network."""

    def serve(request: httpx2.Request) -> httpx2.Response:
        html = (pages or {}).get(str(request.url))
        return httpx2.Response(404) if html is None else httpx2.Response(200, text=html)

    http = httpx2.Client(transport=httpx2.MockTransport(serve))
    watch = Watch(http=http, runner=AgentRunner(backend), ms_client_id=None)
    if microsoft is not None:
        watch = mailbox_watch(tmp_path, watch.runner, microsoft)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=clock)
    app.state.address = address  # as applai serve sets it
    return app


def add_application(engine: Engine, offer_url: str = OFFER, user_id: int = 1, **values: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=user_id, url=f"{offer_url}?{uuid4()}", title="Data engineer",
                      company="Brightlake", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        values = {"state": "created", "form_url": FORM, **values}
        application = Application(user_id=user_id, offer_id=offer.id, **values)
        session.add(application)
        session.flush()
        return application.id


def get_application(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def read_now(client: TestClient, application_id: int, url: str = FORM) -> None:
    """The candidate pastes the form's URL: the form_reader agent reads it at once."""
    pasted = client.put(f"/api/applications/{application_id}/form-url", json={"url": url})
    assert pasted.status_code == 200


def chrome_call(
    settings: Path, event: str, tool: str, response: object = None, **tool_input: Any
) -> int:
    """Claude Code running the settings' hook on one Claude in Chrome call: its exit code."""
    tool = f"mcp__claude-in-chrome__{tool}"
    groups = json.loads(settings.read_text())["hooks"][event]
    command = shlex.split(groups[0]["hooks"][0]["command"])
    call = {"hook_event_name": event, "tool_name": tool, "tool_response": response}
    call["tool_input"] = tool_input
    done = subprocess.run(command, input=json.dumps(call), text=True, capture_output=True)
    return done.returncode


def chrome_hook(settings: Path, event: str, tool: str, response: object = None) -> None:
    assert chrome_call(settings, event, tool, response) == 0


@contextmanager
def served_app(app: Any) -> Generator[str]:
    """The app served on a free local port, as applai serve runs it; its address."""
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    url = app.state.address = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
    try:
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=10)


def wait_until(done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 20
    while not done() and time.monotonic() < deadline:
        time.sleep(0.05)


BLANK, MINE = {"tabId": 101, "url": "chrome://newtab/"}, {"tabId": 102, "url": "about:blank"}


def agent_opens_its_tab(settings: Path, url: str, application_id: int) -> None:
    """The agent opening its tab through its hook, and the extension locking it."""
    chrome_hook(settings, "PreToolUse", "tabs_context_mcp")
    chrome_hook(settings, "PostToolUse", "tabs_context_mcp", {"availableTabs": [BLANK]})
    chrome_hook(settings, "PreToolUse", "tabs_create_mcp")
    chrome_hook(settings, "PostToolUse", "tabs_create_mcp", {"availableTabs": [BLANK, MINE]})
    locked = httpx2.post(f"{url}/api/browser/locks/{application_id}/set", json={"tab_id": 102})
    assert locked.status_code == 204  # the extension, once the hook gave applAI the tab
