"""The send lock the extension runs in every page and frame (extension/lock.js, ADR 0011): cancels
every submit and every click or Enter on a send control in a locked tab, clicked in Chromium as
Claude in Chrome clicks, on a fictional form at example.org."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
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
LINKEDIN = """<!doctype html><title>LinkedIn</title>
<button id="easy" onclick="document.title = 'opened'"><span>Postuler</span></button>
<div role="dialog"><form><button id="send" type="button"
onclick="fetch('/apply/send', {method: 'POST'})">Envoyer la candidature</button></form>
<button id="submit" onclick="fetch('/apply/send', {method: 'POST'})">Submit application</button>
</div>"""


def _in_chromium(
    answer: str, steps: str, origin: str = "https://jobs.example.org",
    start: str = "/apply", html: dict[str, str] | None = None,
    forms_js: str | None = "",
) -> dict[str, Any]:  # fmt: skip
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
                if kind == "click":
                    page.click(target, timeout=2000)
                elif kind == "enter":
                    page.focus(target)
                    page.keyboard.press("Enter")
                elif kind == "fill":
                    selector, _, value = target.partition("=>")
                    page.fill(selector, value)
                elif kind == "reinject":
                    page.evaluate(f"() => {{ globalThis.__applaiAnswer = () => ({target}); }}")
                    page.evaluate(lock_src)
                elif kind == "send":  # applAI's own click (send.js)
                    send_src = SEND_JS.read_text(encoding="utf-8").replace("export ", "")
                    page.evaluate(f"() => {{ {send_src}\n submitForm(); }}")
                elif kind == "wait":
                    page.wait_for_url(f"**{target}", timeout=5000)
                page.wait_for_timeout(150)
            opened = page.evaluate("() => document.getElementById('ville')?.dataset.opened ?? null")
            url = page.url.removeprefix(origin)
            messages = json.loads(
                page.evaluate("() => sessionStorage.getItem('applai-messages')") or "[]"
            )
            return {"title": page.title(), "opened": opened, "url": url,
                    "posted": posted, "loaded": loaded, "messages": messages}  # fmt: skip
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


# A site built of web components: the label is a slot's, outside the shadow root of its button.
SLOTTED = """<!doctype html><title>Brindille Logistique</title>
<x-button id="back"><x-icon></x-icon><span>Retour</span></x-button>
<x-button id="next"><x-icon></x-icon><span>Suivant</span></x-button>
<x-button id="send"><span>Envoyer</span></x-button>
<script>customElements.define("x-icon", class extends HTMLElement {
  connectedCallback() {
    this.attachShadow({mode: "open"}).innerHTML = "<style>:host([type=submit]) {}</style>"
      + "<script>/* apply */</scr" + "ipt><svg><style>i[type=submit] {}</style></svg>";
  }
});
customElements.define("x-button", class extends HTMLElement {
  connectedCallback() {
    this.attachShadow({mode: "open"}).innerHTML =
      "<button type='button'><slot name='icon'></slot><slot></slot></button>";
    this.shadowRoot.querySelector("button").addEventListener("click", () => {
      if (this.id === "send") fetch("/apply/send", {method: "POST", body: "cv"});
      else document.title += ` ${this.id}`;
    });
  }
});</script>"""


@pytest.mark.parametrize(
    ("answer", "posted"), [("{locked: true}", []), ("{locked: false}", ["/apply/send"] * 3)]
)
def test_a_send_button_whose_label_is_slotted_into_its_shadow_root_is_cancelled(
    answer: str, posted: list[str]
):
    done = _in_chromium(
        answer,
        "click #send span; click #send button; enter #send button;"
        " click #back span; click #next span",
        html={"/apply": SLOTTED},
    )
    assert (done["posted"], done["title"]) == (posted, "Brindille Logistique back next")


@pytest.mark.parametrize(
    ("answer", "posted"), [("{locked: true}", []), ("{locked: false}", ["/apply/send"])]
)
def test_applai_s_own_click_on_a_send_button_in_a_shadow_root_is_cancelled_while_locked(
    answer: str, posted: list[str]
):
    field = """<x-field></x-field><script>
customElements.define("x-field", class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: "open"}).innerHTML = "<input name='nom'>"; }
});"""
    done = _in_chromium(answer, "send", html={"/apply": SLOTTED.replace("<script>", field, 1)})
    assert done["posted"] == posted


BANK = "https://carrieres.example.org"  # Exemple Banque's careers site
OFFER = "/offres/4012-charge-de-clientele"
FORM_PAGE = "/mon-compte/ma-candidature-4012"
OFFER_PAGE = f"""<!doctype html><title>Exemple Banque</title>
<a id="open" href="{FORM_PAGE}">Postuler à cette offre</a>
<a id="away" href="https://ats.example.org/exemple-banque/4012">Postuler à cette offre</a>
<a id="hash" href="#" onclick="fetch('/apply/send', {{method: 'POST'}})">Postuler</a>
<a id="styled" role="button" href="{FORM_PAGE}">Postuler</a>
<div role="button" id="js-send" onclick="fetch('/apply/send', {{method: 'POST'}})">Postuler</div>
<form action="/apply/send" method="post"><a id="in-form" href="{FORM_PAGE}">Postuler</a></form>
<form id="sign-in" action="/connexion" method="post"><input name="identifiant" value="jeanne">
<button>Se connecter</button></form>"""
ALLOWED = "{locked: true, hosts: ['carrieres.example.org']}"


def _bank(steps: str, answer: str = ALLOWED, origin: str = BANK) -> dict[str, Any]:
    html = {OFFER: OFFER_PAGE, FORM_PAGE: PAGE_1}
    return _in_chromium(answer, steps, origin=origin, start=OFFER, html=html)


def test_a_postuler_link_to_another_page_of_the_application_s_hosts_opens_it():
    done = _bank(f"enter #open; wait {FORM_PAGE}")
    assert (done["loaded"], done["url"], done["posted"]) == ([OFFER, FORM_PAGE], FORM_PAGE, [])
    clicked = _bank(f"click #open; wait {FORM_PAGE}")
    assert (clicked["url"], clicked["posted"]) == (FORM_PAGE, [])


def test_the_same_postuler_link_on_a_host_not_allowed_for_the_application_is_cancelled():
    for origin, answer in [("https://jobs.example.org", ALLOWED), (BANK, "{locked: true}")]:
        done = _bank("click #open; enter #open", answer, origin)
        assert (done["loaded"], done["url"], done["posted"]) == ([OFFER], OFFER, [])
    off_site = _bank("click #away; enter #away")
    assert (off_site["loaded"], off_site["url"]) == ([OFFER], OFFER)


def test_a_postuler_control_that_is_no_plain_link_and_every_submit_stay_cancelled():
    done = _bank(
        "click #hash; click #styled; click #js-send; click #in-form; enter #in-form;"
        " click #sign-in button; enter input[name=identifiant]"
    )
    assert (done["loaded"], done["url"], done["posted"]) == ([OFFER], OFFER, [])


SIGN_IN_PAGE = """<!doctype html><title>Exemple Banque</title>
<form id="sign-in" action="/connexion" method="post"><input name="identifiant" value="jeanne">
<input type="password" name="mot-de-passe">%s<button>Submit</button></form>"""
COPILOT = "{locked: true, hosts: ['carrieres.example.org'], copilot: true}"


CV_FIELD = "<input type='file' name='cv'>"


@pytest.mark.parametrize(
    ("answer", "file", "posted"),
    [
        (COPILOT, "", ["/connexion"]),
        (COPILOT, CV_FIELD, []),
        (ALLOWED, "", []),
        (ALLOWED, CV_FIELD, []),
    ],
)
def test_in_a_copilot_tab_only_a_form_with_a_password_field_and_no_file_field_submits(
    answer: str, file: str, posted: list[str]
):
    html = {OFFER: SIGN_IN_PAGE % file}
    clicked = _in_chromium(answer, "click #sign-in button", BANK, OFFER, html)
    entered = _in_chromium(answer, "enter input[name=identifiant]", BANK, OFFER, html)
    assert (clicked["posted"], entered["posted"]) == (posted, posted)


def test_reads_mode_lets_send_through_reads_edited_fields_and_captures_next_page():
    done = _in_chromium(
        "{locked: true, reads: true}",
        "fill input[name=nom]=>Jeanne Dupont; click button; wait /apply/2;"
        " fill #ville=>Lyon 3e; click #apply button",
    )
    assert done["posted"] == ["/apply/send"]
    fields_msgs = [m for m in done["messages"] if m["type"] == "applai-copilot-fields"]
    send_msgs = [m for m in done["messages"] if m["type"] == "applai-copilot-send"]
    assert fields_msgs == [{"type": "applai-copilot-fields",
                            "fields": [{"label": "Nom", "value": "Jeanne Dupont"}]}]  # fmt: skip
    assert len(send_msgs) == 1
    assert send_msgs[0]["readError"] is False
    assert send_msgs[0]["url"] == "https://jobs.example.org/apply/2"
    assert "Envoyer" in send_msgs[0]["beforeText"]
    assert {"label": "Ville", "value": "Lyon 3e"} in send_msgs[0]["fields"]


def test_reads_mode_sends_without_delay_when_read_form_fails():
    for forms_js in ("export function readForm() { throw new Error('broken'); }", None):
        done = _in_chromium(
            "{locked: true, reads: true}",
            "click #apply button",
            start="/apply/2",
            forms_js=forms_js,
        )
        assert done["posted"] == ["/apply/send"]
        assert len(done["messages"]) == 1
        assert (done["messages"][0]["type"], done["messages"][0]["readError"],
                done["messages"][0]["fields"]) == ("applai-copilot-send", True, None)  # fmt: skip


def test_reinjecting_lock_switches_between_locked_and_reads_modes():
    done = _in_chromium(
        "{locked: true}",
        "click #js-send; reinject {locked: true, reads: true}; click #js-send;"
        " reinject {locked: true}; click #js-send",
        start="/apply/2",
    )
    assert done["posted"] == ["/apply/send"]
    assert [m["type"] for m in done["messages"]] == ["applai-copilot-send"]


def test_reads_mode_reports_no_send_for_a_submit_without_send_word_and_the_page_as_shown():
    page = (
        "<!doctype html><title>Brindille Logistique</title><h1>Chef de quai</h1>"
        "<p>Merci de postuler</p><p hidden>Candidature envoyée</p>"
        "<form onsubmit='return false'><input name='nom' value='Jeanne Exemple'>"
        "<button type='submit'>Enregistrer</button></form>"
        "<form action='/apply/send' method='post'><button id='go'>Envoyer</button></form>"
    )
    done = _in_chromium(
        "{locked: true, reads: true}", "click form button; click #go", html={"/apply": page}
    )
    assert [m["type"] for m in done["messages"]] == ["applai-copilot-send", "applai-copilot-saved"]
    before = done["messages"][0]["beforeText"]  # read as isConfirmed reads the page after (send.js)
    assert "Chef de quai Merci de postuler" in before and "envoyée" not in before
    assert done["posted"] == ["/apply/send"]


LEAVE = (
    "<!doctype html><title>Brindille Logistique</title><label>Nom <input name='nom'></label>"
    "<a id='leave' href='/apply/2'>Retour à l'accueil</a>"
)
BROKEN = "export function readForm() { throw new Error('broken'); }"


def _left(answer: str, steps: str, forms_js: str | None = "") -> dict[str, Any]:
    pages = {"/apply": LEAVE, "/apply/2": PAGE_2}
    return _in_chromium(answer, steps, html=pages, forms_js=forms_js)


def _saved(done: dict[str, Any]) -> list[dict[str, Any]]:
    return [m for m in done["messages"] if m["type"] == "applai-copilot-saved"]


def test_reads_mode_saves_the_fields_as_the_page_is_left_and_never_delays_the_navigation():
    done = _left(
        "{locked: true, reads: true}", "fill input[name=nom]=>Jeanne Dupont-Martin; click #leave"
    )
    fields = [{"label": "Nom", "value": "Jeanne Dupont-Martin"}]
    assert _saved(done) == [{"type": "applai-copilot-saved", "fields": fields}]
    assert (done["loaded"], done["url"]) == (["/apply", "/apply/2"], "/apply/2")


def test_a_tab_that_is_not_in_reads_mode_saves_nothing_when_left():
    done = _left("{locked: true}", "fill input[name=nom]=>Jeanne Dupont-Martin; click #leave")
    assert (_saved(done), done["url"]) == ([], "/apply/2")


def test_a_read_that_fails_as_the_page_is_left_saves_nothing_and_the_page_still_goes():
    done = _left("{locked: true, reads: true}", "click #leave", BROKEN)
    assert (_saved(done), done["loaded"], done["url"]) == ([], ["/apply", "/apply/2"], "/apply/2")


SEND_LOCK_JS = Path(__file__).parents[1] / "extension" / "background" / "send_lock.js"


def _after_a_reload(old_id: str, steps: Callable[[Callable[[str], None], Page], None]) -> int:
    """The sends posted once the extension that locked the page was reloaded: its lock.js stays in
    its own world, where chrome.runtime.id is old_id, none once Chrome cut it off, and steps run
    scripts in the reloaded extension's world."""
    source = SEND_LOCK_JS.read_text(encoding="utf-8")
    unlock = (
        source[source.index("function unlockPage()") :].split("\n}\n")[0] + "\n}\nunlockPage();"
    )
    scripts = {"lock.js": LOCK_JS.read_text(encoding="utf-8"), "unlockPage": unlock}
    answer = "chrome = {runtime: {id: %s, sendMessage: async () => ({locked: true})}};"
    posted: list[str] = []

    def serve(route: Route) -> None:
        if route.request.method == "POST":
            posted.append(route.request.url)
        route.fulfill(status=200, content_type="text/html", body=PAGE_2)

    def _run(browser: Browser) -> int:
        context = browser.new_context()
        try:
            context.route("https://jobs.example.org/**", serve)
            page = context.new_page()
            page.goto("https://jobs.example.org/apply/2")
            chrome: Any = context.new_cdp_session(page)
            frame = chrome.send("Page.getFrameTree")["frameTree"]["frame"]["id"]

            def world(runtime_id: str) -> Callable[[str], None]:
                made = chrome.send("Page.createIsolatedWorld", {"frameId": frame})
                ran = {"contextId": made["executionContextId"], "awaitPromise": True}

                def run(script: str) -> None:
                    code = scripts.get(script, script)
                    done = chrome.send("Runtime.evaluate", {**ran, "expression": code})
                    assert "exceptionDetails" not in done, done
                    page.wait_for_timeout(50)

                run(answer % runtime_id)
                return run

            old = world("'applai'")
            old("lock.js")
            page.click("#js-send")
            assert posted == []
            old(f"chrome.runtime.id = {old_id};")
            steps(world("'applai'"), page)
            page.click("#js-send")
            page.wait_for_timeout(150)
            return len(posted)
        finally:
            context.close()

    return run_in_chromium(_run)


def test_a_reloaded_extension_s_lock_takes_over_the_one_left_in_the_page():
    def locked_then_lifted(run: Callable[[str], None], page: Page) -> None:
        run("lock.js")
        page.click("#js-send")  # cancelled by the new lock: only the last click may be posted
        run("unlockPage")

    assert _after_a_reload("undefined", locked_then_lifted) == 1
    assert _after_a_reload("undefined", lambda run, _: run("lock.js")) == 0


def test_until_the_tab_is_lifted_the_lock_left_there_still_runs_before_the_page_s_own_handlers():
    send = "addEventListener('click', () => fetch('/apply/send', {method: 'POST'}), true)"

    def locked_again(run: Callable[[str], None], page: Page) -> None:
        page.evaluate(send)  # on the page before the new lock, which it would outrun
        run("lock.js")

    assert _after_a_reload("undefined", locked_again) == 0


def test_a_copilot_tab_ready_for_the_candidate_is_theirs_to_send_after_a_reload():
    def reads(run: Callable[[str], None], _: Page) -> None:
        run("chrome.runtime.sendMessage = async () => ({locked: true, reads: true});")
        run("lock.js")

    assert _after_a_reload("undefined", reads) == 1


def test_a_lock_lifted_before_the_reloaded_extension_locked_again_lets_the_send_through():
    assert _after_a_reload("undefined", lambda run, _: run("unlockPage")) == 1


def test_a_lock_whose_extension_still_runs_is_never_taken_over():
    assert _after_a_reload("'applai'", lambda run, _: run("unlockPage")) == 0
