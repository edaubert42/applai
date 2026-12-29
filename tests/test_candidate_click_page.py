"""The candidate's own click in a copilot tab where no agent works (ADR 0024, extension/lock.js):
it always goes through, with the submit it causes; a script's never does. Clicked in Chromium on
a fictional form at example.org: page.click and the keyboard give trusted events, as a hand does."""

from pathlib import Path
from typing import Any

import pytest
from lock_page import lock_page

THEIRS = "{locked: true, copilot: true}"
AGENT_WORKS = "{locked: true}"
CANCELLED = {"type": "applai-lock-cancelled"}  # what the worker says in the page (send_lock.js)
SENT, NEXT = "/apply/send", "/apply/next"
# Two forms: the application's, then the page's newsletter. #later checks, then submits.
FORMS = f"""<!doctype html><title>Brindille Logistique</title>
<form id="apply" action="{SENT}" method="post"><label>Nom <input name="nom" value="Jeanne"></label>
<button id="next" formaction="{NEXT}">Suivant</button><button id="send">Envoyer</button>
<button id="later" type="button" onclick="setTimeout(() => this.form.requestSubmit(), 100)">
Envoyer ma candidature</button><label id="label" for="send">Fini</label></form>
<form id="news" onsubmit="return false"><input name="mail"><button id="subscribe">Continuer</button>
</form><div id="card" onclick="document.querySelector('#send').click()">Terminer</div>
<button id="loose" onclick="fetch('{SENT}', {{method: 'POST'}})">Envoyer</button>
<button id="banner">Continuer</button>"""
# The same form drawn by a web component: its fields in a shadow root, its buttons' labels slotted.
SHADOW = f"""<!doctype html><title>Brindille Logistique</title><x-form></x-form><script>
customElements.define("x-button", class extends HTMLElement {{ connectedCallback() {{
  this.attachShadow({{mode: "open"}}).innerHTML =
    "<style>b {{ color: red }}</style><button type='button'><slot></slot></button>";
  this.shadowRoot.querySelector("button").addEventListener("click", () => {{
    const form = this.closest("form");
    form.action = this.id === "next" ? "{NEXT}" : "{SENT}";
    form.requestSubmit(); }});
}} }});
customElements.define("x-form", class extends HTMLElement {{ connectedCallback() {{
  this.attachShadow({{mode: "open"}}).innerHTML = `<form id="apply" action="{SENT}" method="post">
    <label>Nom <input name="nom" value="Jeanne"></label><x-button id="next">Suivant</x-button>
    <x-button id="send">Envoyer</x-button><button hidden></button></form>`;
}} }});</script>"""


def _clicked(answer: str, steps: str, page: str = FORMS) -> dict[str, Any]:
    return lock_page(answer, steps, html={"/apply": page})


def _types(done: dict[str, Any]) -> list[str]:
    return [message["type"].removeprefix("applai-copilot-") for message in done["messages"]]


@pytest.mark.parametrize("page", [FORMS, SHADOW], ids=["plain", "shadow"])
@pytest.mark.parametrize(
    ("step", "posted", "told"),
    [
        ("click #next", NEXT, ["fields"]),
        ("click #send", SENT, ["send"]),
        ("enter #send", SENT, ["send"]),
        ("enter input[name=nom]", None, None),
    ],
)
def test_the_candidate_s_click_on_next_or_send_and_enter_in_a_field_submit_the_form(
    page: str, step: str, posted: str | None, told: list[str] | None
):
    step = step.replace("enter #send", "enter #send button") if page is SHADOW else step
    done = _clicked(THEIRS, step, page)
    if posted is None:  # Enter presses the form's first button: « Suivant », hidden in the shadow
        posted, told = (NEXT, ["fields"]) if page is FORMS else (SENT, [])
    assert (done["posted"], _types(done)) == ([posted], told)


@pytest.mark.parametrize("step", ["click #later; wait /apply/send", "click #card", "click #loose"])
def test_a_submit_the_candidate_s_click_causes_goes_through_at_once_or_once_the_site_checked(
    step: str,
):
    done = _clicked(THEIRS, step)
    assert (done["posted"], _types(done)) == ([SENT], ["send"])


SCRIPTED = {
    "click": "SEND.click()",
    "requestSubmit": "FORM.requestSubmit()",
    "dispatched-submit": "FORM.dispatchEvent(new SubmitEvent('submit', {cancelable: true}))"
    " && fetch('/apply/send', {method: 'POST'})",
    "dispatched-click": "(SEND.shadowRoot?.querySelector('button') ?? SEND)"
    ".dispatchEvent(new MouseEvent('click', {bubbles: true, cancelable: true, composed: true}))",
}
IN = {FORMS: "document", SHADOW: "document.querySelector('x-form').shadowRoot"}


@pytest.mark.parametrize("before", ["", "click input[name=nom]; ", "fill input[name=nom]=>Zoé; "])
@pytest.mark.parametrize("page", [FORMS, SHADOW], ids=["plain", "shadow"])
@pytest.mark.parametrize("script", SCRIPTED.values(), ids=SCRIPTED)
def test_a_script_s_click_or_submit_is_cancelled_also_just_after_a_click_on_a_field(
    script: str, page: str, before: str
):
    script = script.replace("SEND", f"{IN[page]}.querySelector('#send')")
    script = script.replace("FORM", f"{IN[page]}.querySelector('#apply')")
    done = _clicked(THEIRS, f"{before}script {script}", page)
    assert (done["posted"], done["messages"]) == ([], [])


@pytest.mark.parametrize(
    "script",
    [
        "document.querySelector('#send').click()",
        "document.querySelector('#apply').requestSubmit()",
        "document.querySelector('#label').click()",
        "document.querySelector('#loose').click()",
    ],
)
def test_a_script_s_send_just_after_a_click_on_another_form_s_button_is_cancelled(script: str):
    done = _clicked(THEIRS, f"click #subscribe; script {script}")
    assert (done["posted"], _types(done)) == ([], ["fields"])


def test_a_click_on_a_button_in_no_form_lets_no_script_s_send_pass_later():
    later = "script document.querySelector('#send').click(); script apply.requestSubmit()"
    done = _clicked(THEIRS, f"click #banner; {later}")
    assert (done["posted"], _types(done)) == ([], ["fields"])


@pytest.mark.parametrize("page", [FORMS, SHADOW], ids=["plain", "shadow"])
def test_while_an_agent_works_in_the_tab_every_send_is_cancelled_trusted_or_not(page: str):
    send = f"{IN[page]}.querySelector('#send').click()"
    done = _clicked(AGENT_WORKS, f"click #send; enter #send; script {send}", page)
    assert (done["posted"], done["messages"]) == ([], [CANCELLED])  # said once, not at each click


@pytest.mark.parametrize(
    ("answer", "page", "steps", "told"),
    [
        (AGENT_WORKS, FORMS, "click #next; click #next; click #send", [CANCELLED]),  # its submit is
        (AGENT_WORKS, FORMS, "script SEND; script SUBMIT; click input[name=nom]", []),
        (AGENT_WORKS, FORMS, "script SEND; click #send; script SEND", [CANCELLED]),
        (AGENT_WORKS, SHADOW, "script SEND; click input[name=nom]", []),
        (AGENT_WORKS, SHADOW, "script SEND; click #send; click #send", [CANCELLED]),
        ("new Promise(() => {})", FORMS, "click #send", []),  # applAI has not said whose tab it is
    ],
)
def test_only_a_click_of_the_candidate_s_cancelled_in_a_locked_tab_is_told_once(
    answer: str, page: str, steps: str, told: list[dict[str, str]]
):
    steps = steps.replace("SEND", f"{IN[page]}.querySelector('#send').click()")
    steps = steps.replace("SUBMIT", f"{IN[page]}.querySelector('#apply').requestSubmit()")
    done = _clicked(answer, steps, page)
    assert (done["posted"], done["messages"]) == ([], told)


def test_an_agent_that_starts_locks_the_page_as_its_script_runs_again_before_the_worker_answers():
    waits = "new Promise(() => {})"
    done = _clicked(THEIRS, f"reinject {waits}; click #send; click #loose; click #later")
    assert (done["posted"], done["messages"]) == ([], [CANCELLED])
    back = _clicked(AGENT_WORKS, f"click #send; reinject {THEIRS}; click #send")
    assert (back["posted"], _types(back)) == ([SENT], [CANCELLED["type"], "send"])


OPENS = """<!doctype html><title>Offre</title><input type="search" name="q">
<button id="open" onclick="document.title = 'opened'">Postuler</button>
<form id="go" onsubmit="document.title += ' form'; return false"><input type="hidden" name="offre">
<button>Postuler à cette offre</button></form>%s"""


def test_a_postuler_that_only_opens_the_form_goes_through_and_is_reported_as_no_send():
    opened = _clicked(THEIRS, "click #open; click #go button", OPENS % "")
    assert (opened["title"], opened["messages"]) == ("opened form", [])
    asks_a_cv = OPENS % "<label>CV <input type='file' name='cv'></label>"
    assert _types(_clicked(THEIRS, "click #open", asks_a_cv)) == ["send"]


# The fields drawn by a web component: one in its shadow root, under a <style> and a slot.
SHADOW_FIELDS = """<!doctype html><title>Offre</title><form id="go" onsubmit="return false">
<x-field></x-field><button>Postuler</button></form><script>
customElements.define("x-field", class extends HTMLElement { connectedCallback() {
  this.attachShadow({mode: "open"}).innerHTML =
    "<style>b { color: red }</style><slot></slot><input name='nom'>"; } });</script>"""
NO_FORM = """<!doctype html><title>Offre</title><label>Nom <input name="nom"></label>
<button id="open">Postuler</button>"""


def test_a_postuler_with_fields_in_shadow_roots_or_typed_in_no_form_is_reported_as_a_send():
    assert _types(_clicked(THEIRS, "click button", SHADOW_FIELDS)) == ["send"]
    assert _types(_clicked(THEIRS, "fill input=>Zoé; click #open", NO_FORM)) == ["send"]
    assert _types(_clicked(THEIRS, "click #open", NO_FORM)) == []


# An offer page's own controls, in no form and in a web component's shadow root, under a <style> and
# a slot: but for its message, none is an application's field, left as drawn or changed.
OFFER = """<!doctype html><title>Offre</title><x-offer><button id="open">Postuler</button></x-offer>
<script>customElements.define("x-offer", class extends HTMLElement { connectedCallback() {
  this.attachShadow({mode: "open"}).innerHTML = `<style>b { color: red }</style>
<input placeholder="Ville" value="Lyon"><input id="quoi" type="search" value="logistique">
<div role="search"><input id="mots" aria-label="Mots"></div><fieldset><legend>Cookies</legend>
<input type="checkbox" name="cookies" id="stats"><input type="checkbox" name="cookies"></fieldset>
<select><option value="date">Date</option><option value="lieu">Lieu</option></select>
<textarea aria-label="Message"></textarea><slot></slot>`; } });</script>"""
ACCOUNT = """<!doctype html><title>Offre</title><button id="open">Postuler</button>
<label>E-mail <input type="email" name="mail" value="jeanne@example.org"></label>"""
# An account's address in a job alert's form, and the application's last page: a box to tick.
ALERT = ACCOUNT.replace("<label>", "<form id='alerte'><label>") + "<button>Créer</button></form>"
CONSENT = "script document.querySelector('label').innerHTML = '<input type=checkbox id=ok> Accord'"
REDRAW = "script document.querySelector('label').innerHTML = 'Nom <input name=nom value=Zoé>'"


@pytest.mark.parametrize(
    "before",
    ["", "click #stats; ", "choose select=>lieu; ", "fill #quoi=>quai; ", "fill #mots=>quai; "],
)
def test_a_postuler_beside_an_offer_page_s_own_controls_is_reported_as_no_send(before: str):
    assert _types(_clicked(THEIRS, f"{before}click #open", OFFER)) == []


@pytest.mark.parametrize(
    ("before", "page"),
    [
        ("", ACCOUNT),
        ("fill textarea=>Bonjour; ", OFFER),
        (f"fill input=>Zoé; {REDRAW}; ", NO_FORM),
        (f"fill input=>Zoé; {CONSENT}; click #ok; ", NO_FORM),
        ("fill input=>zoe@example.org; ", ALERT),
    ],
    ids=["address-prefilled", "typed-in-shadow", "typed-redrawn", "typed-then-box", "alert-typed"],
)
def test_a_postuler_in_no_form_with_an_address_or_a_text_typed_is_a_send(before: str, page: str):
    assert _types(_clicked(THEIRS, f"{before}click #open", page)) == ["send"]


def test_an_address_in_another_form_or_a_box_ticked_with_nothing_typed_makes_no_send():
    assert _types(_clicked(THEIRS, "click #open", ALERT)) == []
    assert _types(_clicked(THEIRS, f"{CONSENT}; click #ok; click #open", NO_FORM)) == []


def test_the_candidate_s_sign_in_goes_through_and_is_reported_as_no_send():
    sign_in = """<!doctype html><title>Connexion</title><form action="/connexion" method="post">
<input name="identifiant"><input type="password" name="passe"><button>Submit</button></form>"""
    done = _clicked(THEIRS, "click button", sign_in)
    assert (done["posted"], done["messages"]) == (["/connexion"], [])


def test_the_send_goes_through_when_its_fields_cannot_be_read():
    broken = "export function readForm() { throw new Error('broken'); }"
    done = lock_page(THEIRS, "click #send", html={"/apply": FORMS}, forms_js=broken)
    sent = [(m["type"], m["readError"], m["fields"]) for m in done["messages"]]
    assert (done["posted"], sent) == ([SENT], [("applai-copilot-send", True, None)])


FILL_JS = (Path(__file__).parents[1] / "extension" / "fill.js").read_text(encoding="utf-8")
# The country's list is drawn 1 s after its click: the fill waits, its next field still empty.
FILLED_SLOWLY = f"""<!doctype html><meta charset="utf-8"><title>Brindille Logistique</title><form>
<label for="pays">Pays</label><button id="pays" type="button" aria-haspopup="listbox"
aria-controls="liste" onclick="setTimeout(() => {{ liste.hidden = false; }}, 1000)">Choisir</button>
<ul id="liste" role="listbox" hidden><li role="option" onclick="pays.textContent = 'France'">France
</li></ul><label>Nom <input name="nom"></label><button id="next" type="button"
onclick="fetch('{NEXT}', {{method: 'POST'}})">Suivant</button><button id="send">Envoyer</button>
</form><script>{FILL_JS.replace("export ", "")}
const start = () => fillFields(null, [
  {{field: 0, label: "Pays", kind: "choose", value: ["France"]}},
  {{field: 1, label: "Nom", kind: "fill", value: "Jeanne"}}], {{}}).then((done) => {{
    document.title = JSON.stringify([done?.map((one) => one.result) ?? null, nom.value]); }});
const nom = document.querySelector("[name=nom]");</script>"""


def test_next_clicked_while_code_fills_goes_through_and_the_fill_stops_with_no_report():
    scripted = "script document.querySelector('#next').click()"
    waits = f"{scripted}; script await new Promise((done) => setTimeout(done, 1500))"
    filled = _clicked(THEIRS, f"script start(); {waits}", FILLED_SLOWLY)
    assert (filled["title"], filled["posted"]) == ('[["held","held"],"Jeanne"]', [])
    left = _clicked(THEIRS, f"script start(); click #next; {waits}", FILLED_SLOWLY)
    assert (left["title"], left["posted"][0]) == ('[null,""]', NEXT)
