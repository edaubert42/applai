"""Runs extension/lock.js in Chromium on fictional pages, with the worker faked, for the tests of
the send lock (tests/test_send_lock_page.py) and of the candidate's click."""

import json
from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Page, Route

from applai.texts.pdf.printing import run_in_chromium

LOCK_JS = Path(__file__).parents[1] / "extension" / "lock.js"
FORMS_JS = Path(__file__).parents[1] / "extension" / "forms.js"
SEND_JS = Path(__file__).parents[1] / "extension" / "send.js"
PAGE_1 = (
    "<!doctype html><title>Brindille Logistique</title><form><label>Nom <input name='nom'></label>"
    "<button type='button' onclick=\"location.href = '/apply/2'\">Suivant</button></form>"
)
PAGE_2 = """<!doctype html><title>Brindille Logistique</title>
<label>Ville <input id="ville" role="combobox" onclick="this.dataset.opened = 'yes'"></label>
<form id="apply" action="/apply/send" method="post"><input name="nom" value="Jeanne Exemple">
<button type="submit">Envoyer ma candidature</button></form>
<div role="button" id="js-send" onclick="fetch('/apply/send', {method: 'POST', body: 'cv'})">
<span>Postuler</span></div>
<button id="next" type="button" onclick="document.title = 'Page 3'">Suivant</button>
<script>document.getElementById("apply").addEventListener("submit", (e) => {
  e.preventDefault(); fetch("/apply/send", {method: "POST", body: new FormData(e.target)});
});</script>"""


_SEND_SRC = SEND_JS.read_text(encoding="utf-8").replace("export ", "")


def _play(page: Page, kind: str, target: str, lock_src: str) -> None:
    """One step, as the candidate, the page's script or the worker."""
    if kind == "click":
        page.click(target, timeout=2000)
    elif kind == "enter":
        page.press(target, "Enter")
    elif kind == "fill":
        selector, _, value = target.partition("=>")
        page.fill(selector, value)
    elif kind == "choose":
        selector, _, value = target.partition("=>")
        page.select_option(selector, value)
    elif kind == "reinject":
        page.evaluate(f"() => {{ globalThis.__applaiAnswer = () => ({target}); }}")
        page.evaluate(lock_src)
    elif kind == "send":  # applAI's own click (send.js)
        page.evaluate(f"() => {{ {_SEND_SRC}\n submitForm(); }}")
    elif kind == "script":  # the page's own, no click of the candidate's
        page.evaluate(f"async () => {{ {target}; }}")
    elif kind == "wait":
        page.wait_for_url(f"**{target}", timeout=5000)


def lock_page(
    answer: str,
    steps: str,
    origin: str = "https://jobs.example.org",
    start: str = "/apply",
    html: dict[str, str] | None = None,
    forms_js: str | None = "",
) -> dict[str, Any]:
    """Run lock.js at document_start in every page and frame with the worker's answer, then run
    the steps as trusted clicks and keys; return what the site and worker received."""
    pages = html or {"/apply": PAGE_1, "/apply/2": PAGE_2}
    forms_src = FORMS_JS.read_text(encoding="utf-8") if forms_js == "" else forms_js
    get_url = f"getURL: () => {origin + '/__applai/forms.js'!r}," if forms_src is not None else ""
    lock_src = LOCK_JS.read_text(encoding="utf-8")
    worker = (
        f"globalThis.__applaiAnswer = () => ({answer});\n"
        f"globalThis.chrome = {{runtime: {{{get_url} sendMessage: async (msg) => "
        "(msg?.type === 'applai-lock' ? globalThis.__applaiAnswer()"
        " : globalThis.__applaiRecord(msg))}};\n"
        # kept in the tab's session storage, which a page left on the way survives
        "globalThis.__applaiRecord = (msg) => { const key = 'applai-messages';"
        " const all = JSON.parse(sessionStorage.getItem(key) ?? '[]'); all.push(msg);"
        " sessionStorage.setItem(key, JSON.stringify(all)); };\n"
    )
    script = worker + lock_src

    def _run(browser: Browser) -> dict[str, Any]:
        posted: list[str] = []
        loaded: list[str] = []

        def serve(route: Route) -> None:
            path = route.request.url.removeprefix(origin).split("?")[0]
            if path == "/__applai/forms.js" and forms_src is not None:
                route.fulfill(status=200, content_type="application/javascript", body=forms_src)
            elif route.request.method == "POST":
                posted.append(path)
                route.fulfill(status=200, body="Merci")
            else:
                loaded.append(path)
                route.fulfill(status=200, content_type="text/html", body=pages.get(path, "Merci"))

        context = browser.new_context()
        try:
            context.add_init_script(script=script)
            context.route(f"{origin}/**", serve)
            page = context.new_page()
            page.goto(f"{origin}{start}")
            for step in steps.split(";"):
                kind, _, target = step.strip().partition(" ")
                _play(page, kind, target, lock_src)
                page.wait_for_timeout(150)
            opened = page.evaluate("() => document.getElementById('ville')?.dataset.opened ?? null")
            messages = json.loads(
                page.evaluate("() => sessionStorage.getItem('applai-messages')") or "[]"
            )
            return {
                "title": page.title(),
                "opened": opened,
                "url": page.url.removeprefix(origin),
                "posted": posted,
                "loaded": loaded,
                "messages": messages,
            }
        finally:
            context.close()

    return run_in_chromium(_run)
