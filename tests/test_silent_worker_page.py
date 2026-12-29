"""lock.js (ADR 0025) when the extension's worker does not answer: it reads the stored locks itself,
and the site's sends go through unless an agent's tab may be locked. Clicked in Chromium, on a
fictional form at example.org."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Route

from applai.texts.pdf.printing import run_in_chromium

LOCK_JS = Path(__file__).parents[1] / "extension" / "lock.js"
PAGE = """<!doctype html><title>Brindille Logistique</title>
<form action="/apply/send" method="post" target="sent"><input name="nom" value="Jeanne Exemple">
<button>Envoyer ma candidature</button></form><iframe name="sent"></iframe>"""
SILENT = "new Promise(() => {})"
GONE = "Promise.reject(new Error('Could not establish connection.'))"
NOT_IT = "Promise.resolve(undefined)"  # the side panel's page, open, hears the question too
AGENT = {"7": {"applicationId": 3, "reads": False, "allowedHosts": ["ats.example.org"]}}
WAIT_MS = 2300  # past lock.js's wait for the worker


def _sends(
    worker: str,
    stored: str,
    wait_ms: int = WAIT_MS,
    late_answer: bool = False,
    run_again: bool = False,
) -> int:
    """The sends posted by a click made wait_ms after the page loaded. worker: its answer to
    lock.js, given just before the click with late_answer; stored: what its storage gives;
    run_again: the page was answered locked first, then lock.js ran again, the worker silent."""
    first = "Promise.resolve({locked: true})" if run_again else worker
    lock_js = LOCK_JS.read_text(encoding="utf-8")
    chrome = (
        f"globalThis.chrome = {{runtime: {{id: 'applai', sendMessage: () => {first}}},"
        f" storage: {{local: {{get: () => {stored}}}}}}};\n"
    )
    posted: list[str] = []

    def serve(route: Route) -> None:
        if route.request.method == "POST":
            posted.append(route.request.url)
        route.fulfill(status=200, content_type="text/html", body=PAGE)

    def _run(browser: Browser) -> int:
        context = browser.new_context()
        try:
            context.add_init_script(script=chrome + lock_js)
            context.route("https://jobs.example.org/**", serve)
            page = context.new_page()
            page.goto("https://jobs.example.org/apply")
            if run_again:
                page.wait_for_timeout(100)
                page.evaluate(f"() => {{ chrome.runtime.sendMessage = () => {worker}; }}")
                page.evaluate(lock_js)
            page.wait_for_timeout(wait_ms)
            if late_answer:
                page.evaluate("() => globalThis.answerNow()")
            page.click("form button")
            page.wait_for_timeout(150)
            return len(posted)
        finally:
            context.close()

    return run_in_chromium(_run)


def _stored(locks: object) -> str:
    return f"Promise.resolve({json.dumps({'send-locks': locks} if locks is not None else {})})"


@pytest.mark.parametrize("worker", [SILENT, GONE, NOT_IT])
@pytest.mark.parametrize(
    "locks",
    [
        None,  # none was ever kept
        {},
        {"7": {"applicationId": 3, "reads": False, "lifted": True}},  # past final validation
        {"7": {"applicationId": 3, "reads": True, "copilot": True}},  # the candidate's to send
    ],
)
def test_without_an_answer_and_with_no_agent_s_tab_locked_the_candidate_s_click_sends(
    worker: str, locks: object
):
    assert _sends(worker, _stored(locks)) == 1


@pytest.mark.parametrize("worker", [SILENT, GONE, NOT_IT])
@pytest.mark.parametrize(
    "stored",
    [
        _stored(AGENT),  # maybe this tab, sent to another host by its site
        _stored({"7": 3}),  # as an older version kept it
        _stored({"7": {"applicationId": 3, "reads": False, "copilot": True}}),
        _stored({"7": None}),
        "Promise.reject(new Error('storage unreadable'))",
        SILENT,
    ],
)
def test_without_an_answer_a_tab_that_may_be_an_agent_s_stays_locked(worker: str, stored: str):
    assert _sends(worker, stored) == 0


def test_the_worker_has_two_seconds_to_answer_before_the_stored_locks_are_read():
    assert _sends(SILENT, _stored({}), wait_ms=300) == 0


def test_an_answer_that_comes_late_locks_the_tab_again():
    late = "new Promise((done) => { globalThis.answerNow = () => done({locked: true}); })"
    assert _sends(late, _stored({})) == 1
    assert _sends(late, _stored({}), late_answer=True) == 0


def test_an_answer_is_never_replaced_by_the_stored_locks():
    assert _sends("Promise.resolve({locked: true})", _stored({})) == 0


@pytest.mark.parametrize("worker", [SILENT, GONE, NOT_IT])
def test_a_locked_page_asked_again_in_silence_follows_the_stored_locks(worker: str):
    filled = {"7": {"applicationId": 3, "reads": True, "copilot": True}}
    assert _sends(worker, _stored(filled), run_again=True) == 1
    assert _sends(worker, _stored(AGENT), run_again=True) == 0


def test_a_page_the_stored_locks_freed_stays_free_when_the_extension_reloads_right_after():
    once = "globalThis.read ? Promise.reject(new Error('reloaded')) : ((globalThis.read = 1), "
    assert _sends(GONE, f"{once}{_stored({})})") == 1
