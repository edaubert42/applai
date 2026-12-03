"""The send lock the extension runs in every page and frame (extension/lock.js, ADR 0011): cancels
every submit and every click or Enter on a send control in a locked tab, clicked in Chromium as
Claude in Chrome clicks, on a fictional form at example.org."""

from pathlib import Path
from typing import Any

from playwright.sync_api import Browser, Route

from applai.cv import run_in_chromium

LOCK_JS = Path(__file__).parents[1] / "extension" / "lock.js"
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
LINKEDIN = """<!doctype html><title>LinkedIn</title>
<button id="easy" onclick="document.title = 'opened'"><span>Postuler</span></button>
<div role="dialog"><form><button id="send" type="button"
onclick="fetch('/apply/send', {method: 'POST'})">Envoyer la candidature</button></form>
<button id="submit" onclick="fetch('/apply/send', {method: 'POST'})">Submit application</button>
</div>"""


def _in_chromium(
    answer: str, steps: str, origin: str = "https://jobs.example.org",
    start: str = "/apply", html: dict[str, str] | None = None,
) -> dict[str, Any]:  # fmt: skip
    """Run lock.js at document_start in every page and frame with the worker's answer, then run
    the steps as trusted clicks and keys; return what the site received."""
    pages = html or {"/apply": PAGE_1, "/apply/2": PAGE_2}
    worker = f"globalThis.chrome = {{runtime: {{sendMessage: async () => ({answer})}}}};"
    script = worker + LOCK_JS.read_text(encoding="utf-8")

    def _run(browser: Browser) -> dict[str, Any]:
        posted: list[str] = []
        loaded: list[str] = []

        def serve(route: Route) -> None:
            path = route.request.url.removeprefix(origin).split("?")[0]
            if route.request.method == "POST":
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
                if kind == "click":
                    page.click(target, timeout=2000)
                elif kind == "enter":
                    page.focus(target)
                    page.keyboard.press("Enter")
                elif kind == "wait":
                    page.wait_for_url(f"**{target}", timeout=5000)
                page.wait_for_timeout(150)
            opened = page.evaluate("() => document.getElementById('ville')?.dataset.opened ?? null")
            url = page.url.removeprefix(origin)
            return {"title": page.title(), "opened": opened, "url": url,
                    "posted": posted, "loaded": loaded}  # fmt: skip
        finally:
            context.close()

    return run_in_chromium(_run)


def test_a_locked_tab_cancels_every_send_after_each_navigation_and_nothing_is_posted():
    done = _in_chromium(
        "{locked: true}",
        "click button; wait /apply/2; click #js-send; click #js-send span;"
        " click #apply button; enter #apply button; enter input[name=nom]",
    )
    assert done["loaded"] == ["/apply", "/apply/2"]
    assert done["posted"] == []
    assert done["url"] == "/apply/2"


def test_clicks_that_do_not_send_still_work_in_a_locked_tab():
    done = _in_chromium("{locked: true}", "click button; wait /apply/2; click #ville; click #next")
    assert done["loaded"] == ["/apply", "/apply/2"]
    assert (done["opened"], done["title"]) == ("yes", "Page 3")
    assert done["posted"] == []


def test_a_tab_whose_lock_status_is_unknown_cancels_sends_until_the_worker_answers():
    done = _in_chromium(
        "new Promise(() => {})", "click button; wait /apply/2; click #js-send; click #apply button"
    )
    assert done["posted"] == []


def test_a_tab_the_worker_says_is_not_locked_sends_as_its_site_does():
    done = _in_chromium("{locked: false}", "click button; wait /apply/2; click #js-send")
    assert done["posted"] == ["/apply/send"]


def test_linkedin_easy_apply_s_first_postuler_opens_its_dialog_and_nothing_else_sends():
    path = "/jobs/view/4012345678/"
    done = _in_chromium(
        "{locked: true}", "click #easy span; click #send; click #submit",
        origin="https://www.linkedin.com", start=path, html={path: LINKEDIN},
    )  # fmt: skip
    assert done["title"] == "opened"
    assert done["posted"] == []
