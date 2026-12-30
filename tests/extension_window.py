"""The extension's window (or side panel) in Chromium beside the real app, chrome.* stubbed."""

import json
import mimetypes
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from copilot_choice_pages import PAGE, URL
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID
from playwright.sync_api import Page, Route

from applai.texts.pdf.printing import run_in_chromium

EXTENSION = Path(__file__).parents[1] / "extension"
APPLAI = "http://127.0.0.1:8000"
TAB = 812
# chrome.* as the window uses it: the active tab (the test may move it), its page, session storage.
STUB = """
const kept = (key) => sessionStorage.getItem("s:" + key);
globalThis.chrome = {
  runtime: {getManifest: () => ({version: "9.9.9"}), sendMessage: async (message) =>
    sessionStorage.setItem("worker", JSON.stringify(message))},
  tabs: {query: async () => [{id: %(tab)d, url: sessionStorage.getItem("tabUrl") || %(url)s}],
    onActivated: {addListener: () => {}}},
  sidePanel: {open: async (options) => sessionStorage.setItem("panel", JSON.stringify(options))},
  scripting: {executeScript: async () => [{result: sessionStorage.getItem("tabHtml") || %(html)s}]},
  storage: {onChanged: {addListener: () => {}}, session: {
    get: async (key) => (kept(key) === null ? {} : {[key]: JSON.parse(kept(key))}),
    set: async (items) => Object.entries(items).forEach(
      ([key, value]) => sessionStorage.setItem("s:" + key, JSON.stringify(value))),
    remove: async (key) => sessionStorage.removeItem("s:" + key),
  }, local: {get: async (key) => JSON.parse(sessionStorage.getItem("local") ?? "{}")}},
};
"""


@dataclass
class Seen:
    """What the window asked applAI, in order, and the hosts it reached."""

    calls: list[tuple[str, str, Any, int]] = field(default_factory=list[tuple[str, str, Any, int]])
    hosts: set[str] = field(default_factory=set[str])

    def posts(self, path: str) -> list[Any]:
        return [body for method, p, body, _ in self.calls if (method, p) == ("POST", path)]


def open_window[T](
    client: TestClient,
    act: Callable[[Page, Seen], T],
    url: str = URL,
    html: str = PAGE,
    offline: bool = False,
    edit: Callable[[str, bytes], bytes] | None = None,
    file: str = "popup.html",
) -> T:
    """Open the window (or the side panel, file) on the tab at url showing html, as Chrome does:
    served at applAI's own origin, its calls answered by the real app with the
    extension's Origin."""
    seen = Seen()

    def serve(route: Route) -> None:
        request, parts = route.request, urlsplit(route.request.url)
        seen.hosts.add(parts.netloc)
        if parts.path.startswith("/__popup/"):
            file = EXTENSION / parts.path.removeprefix("/__popup/")
            kind = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            route.fulfill(body=file.read_bytes(), content_type=kind)
        elif offline:
            route.abort()
        else:
            headers = {
                "Origin": f"chrome-extension://{EXTENSION_ID}",
                "Content-Type": request.headers.get("content-type", ""),
            }
            answer = client.request(
                request.method,
                f"{parts.path}?{parts.query}",
                content=request.post_data_buffer,
                headers=headers,
            )
            body = request.post_data
            sent = json.loads(body) if body else None
            seen.calls.append((request.method, parts.path, sent, answer.status_code))
            content = edit(parts.path, answer.content) if edit else answer.content
            route.fulfill(
                status=answer.status_code,
                body=content,
                content_type=answer.headers.get("content-type"),
            )

    def run(browser: Any) -> T:
        context = browser.new_context(viewport={"width": 400, "height": 700})
        try:
            context.add_init_script(
                script=STUB % {"tab": TAB, "url": json.dumps(url), "html": json.dumps(html)}
            )
            context.route(f"{APPLAI}/**", serve)
            page = context.new_page()
            page.goto(f"{APPLAI}/__popup/{file}")
            return act(page, seen)
        finally:
            context.close()

    return run_in_chromium(run)
