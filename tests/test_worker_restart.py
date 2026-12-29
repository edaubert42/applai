"""The extension's worker after Chrome stopped it: Chrome stops an idle worker, then starts it again
from the scripts it kept, not from the folder. Run in Chromium, worker.js registered over HTTP."""

from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

from playwright.sync_api import Browser

from applai.texts.pdf.printing import run_in_chromium

EXTENSION = Path(__file__).parents[1] / "extension"
REGISTER = """async () => {
  await navigator.serviceWorker.register("/worker.js", {type: "module"});
  await navigator.serviceWorker.ready;
}"""


class _Files(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        pass


def test_the_worker_starts_again_after_chrome_stopped_it():
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(_Files, directory=str(EXTENSION)))
    Thread(target=server.serve_forever, daemon=True).start()
    site = f"http://127.0.0.1:{server.server_port}/"
    errors: list[str] = []

    def restarted(browser: Browser) -> str:
        context = browser.new_context()
        try:
            page = context.new_page()
            page.goto(f"{site}popup.css")
            chrome: Any = context.new_cdp_session(page)
            statuses: list[str] = []

            def updated(event: dict[str, Any]) -> None:
                statuses.extend(version["runningStatus"] for version in event["versions"])

            def failed(event: dict[str, Any]) -> None:
                errors.append(event["errorMessage"]["errorMessage"])

            def settled(*expected: str) -> str:
                for _ in range(200):
                    if statuses and statuses[-1] in expected:
                        break
                    page.wait_for_timeout(50)
                return statuses[-1] if statuses else "never seen"

            chrome.on("ServiceWorker.workerVersionUpdated", updated)
            chrome.on("ServiceWorker.workerErrorReported", failed)
            chrome.send("ServiceWorker.enable")
            page.evaluate(REGISTER)
            assert settled("running") == "running"
            chrome.send("ServiceWorker.stopAllWorkers")
            assert settled("stopped") == "stopped"
            statuses.clear()
            chrome.send("ServiceWorker.startWorker", {"scopeURL": site})
            return settled("running", "stopped")
        finally:
            context.close()

    try:
        assert (run_in_chromium(restarted), errors) == ("running", [])
    finally:
        server.shutdown()
        server.server_close()
