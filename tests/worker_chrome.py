"""The candidate's Chrome for the tests of the extension's worker: its modules run in Chromium
beside the real app and fictional sites; only chrome.* is stubbed, its executeScript run in the
site's page, whose messages (lock.js's) reach the worker's own functions."""

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from extension_pages import EXTENSION
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Error, Page, Route

EXTENSION_FILES = Path(__file__).parents[1] / "extension"
APPLAI = "http://127.0.0.1:8000"

STUB = f"""
const stored = {{}};
const ask = async (path, body) => {{
  const answer = await fetch("{APPLAI}/__chrome/" + path, {{method: "POST", body: JSON.stringify(body)}});
  if (!answer.ok) throw new Error("the page cannot be scripted");
  return answer.json();
}};
const tabs = () => ask("tabs", null);
globalThis.chrome = {{
  runtime: {{getManifest: () => ({{version: "9.9.9"}})}},
  tabs: {{query: tabs, get: async (id) => (await tabs()).find((tab) => tab.id === id)}},
  tabGroups: {{query: async () => [{{id: 1}}]}},
  storage: {{local: {{
    get: async (key) => (key in stored ? {{[key]: stored[key]}} : {{}}),
    set: async (items) => {{ Object.assign(stored, items); }},
    remove: async (key) => {{ delete stored[key]; }},
  }}}},
  scripting: {{executeScript: async ({{target, func, files, args = []}}) =>
    [{{result: await ask("run", [target.tabId, func ? String(func) : files, args])}}]}},
}};
"""  # noqa: E501
ROUND = """async () => {
  const { sendForms } = await import("/__extension/background/sends.js");
  await sendForms(fetch, chrome, () => new Promise((done) => setTimeout(done, 5)));
}"""
CODE_FILL = """async ([applicationId, tabId]) => {
  const { codeFill } = await import("/__extension/code_fill.js");
  const { syncLocks } = await import("/__extension/background/send_lock.js");
  let left = 50; // then the fill stops, as on any error: applAI's clock may never end a wait
  const soon = () => new Promise((done, stop) => setTimeout(left-- ? done : stop, 5));
  await codeFill(applicationId, tabId, fetch, chrome, soon);
  await syncLocks(fetch, chrome);
}"""
MESSAGE = """async ([tabId, message]) => {
  const { lockAnswer } = await import("/__extension/background/send_lock.js");
  const { copilotSend } = await import("/__extension/background/sends.js");
  if (message.type === "applai-lock") return lockAnswer(tabId, chrome);
  const soon = () => new Promise((done) => setTimeout(done, 5));
  if (message.type !== "applai-copilot-send") return null;
  await copilotSend(tabId, message, fetch, chrome, soon);
  return null;
}"""
IN_PAGE = """globalThis.chrome = {runtime: {id: "applai", getURL: (path) => "/__extension/" + path,
  sendMessage: async (message) => (await fetch("/__chrome/message",
    {method: "POST", body: JSON.stringify(message)})).json()}};"""


class Chrome:
    """The candidate's tabs, by id, on pages of fictional sites, and the extension's worker."""

    def __init__(self, browser: Browser, client: TestClient, pages: dict[str, str]) -> None:
        self.clicks: list[str] = []
        self.tabs: dict[int, Page] = {}
        self.reported: dict[int, str] = {}  # the URL Chrome gives, when the page left it since
        self._client, self._pages = client, pages
        self._context = browser.new_context()
        self._context.add_init_script(IN_PAGE)
        self._context.route("**/*", self._serve)
        self._worker = self._context.new_page()
        self._worker.goto(f"{APPLAI}/__extension/popup.css")
        self._worker.evaluate(STUB)

    def open(self, tab_id: int, url: str) -> Page:
        page = self.tabs[tab_id] = self._context.new_page()
        page.goto(url)
        return page

    def send(self) -> None:
        """One round of the worker's sends."""
        self._worker.evaluate(ROUND)

    def code_fill(self, application_id: int, tab_id: int) -> None:
        """The worker's code fill of a copilot tab until it stops, then its sync of the locks."""
        self._worker.evaluate(CODE_FILL, [application_id, tab_id])

    def close(self) -> None:
        self._context.close()

    def _serve(self, route: Route) -> None:
        request, parts = route.request, urlsplit(route.request.url)
        if parts.path.startswith("/__extension/"):
            file = EXTENSION_FILES / parts.path.removeprefix("/__extension/")
            types = {".js": "text/javascript", ".json": "application/json"}
            kind = types.get(file.suffix, "text/css")
            route.fulfill(content_type=kind, body=file.read_bytes())
        elif parts.path == "/__chrome/message":
            sender = next(i for i, page in self.tabs.items() if page == request.frame.page)
            message: Any = json.loads(request.post_data or "")
            route.fulfill(body=json.dumps(self._worker.evaluate(MESSAGE, [sender, message])))
        elif not request.url.startswith(APPLAI):
            if parts.path == "/clicked":
                self.clicks.append(request.headers["referer"])
            page = self._pages.get(request.url, "<h1>À bientôt</h1>")
            route.fulfill(content_type="text/html; charset=utf-8", body=page)
        elif parts.path == "/__chrome/tabs":
            urls = {i: self.reported.get(i, page.url) for i, page in self.tabs.items()}
            there = {"groupId": 1, "status": "complete"}
            route.fulfill(json=[{"id": i, "url": url} | there for i, url in urls.items()])
        elif parts.path == "/__chrome/run":
            asked: list[Any] = json.loads(request.post_data or "")
            run = "([_, script, args]) => (0, eval)(`(${script})`)(...args)"
            if asked[1] == ["lock.js"]:  # the extension's file, not a function
                run = (EXTENSION_FILES / "lock.js").read_text("utf-8")
            try:
                route.fulfill(body=json.dumps(self.tabs[asked[0]].evaluate(run, asked)))
            except Error:  # the page navigates meanwhile: Chrome rejects the script too
                route.fulfill(status=500)
        else:
            headers = EXTENSION | {"Content-Type": "application/json"}
            answer = self._client.request(
                request.method, parts.path, headers=headers, content=request.post_data_buffer
            )
            named = {k: v for k, v in answer.headers.items() if k.startswith("content-disp")}
            route.fulfill(status=answer.status_code, body=answer.content, headers=named)
