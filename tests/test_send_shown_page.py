"""The extension sends the last fill's tab from the page it shows, on the form's site (#1334): at
another address than the form's URL, only when the page shows the labels of the form's last page.
The worker's own sendForms runs in Chromium beside the real app and a fictional site; only
chrome.* is stubbed, its executeScript run in the site's page."""

import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from extension_pages import EXTENSION
from fastapi.testclient import TestClient
from helpers import add_offer
from playwright.sync_api import Browser, Error, Page, Route
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.models import Application
from applai.texts.pdf.printing import run_in_chromium

EXTENSION_FILES = Path(__file__).parents[1] / "extension"
APPLAI = "http://127.0.0.1:8000"
SITE = "https://jobs.example.org"
FORM = f"{SITE}/brindille-logistique/chef-de-quai"  # the offer's page
SCREENING = f"{SITE}/oneclick-ui/publication/7/screening"  # the form's last page
SUCCESS = f"{SITE}/oneclick-ui/publication/7/success"
TAB, OTHER_TAB = 7, 8


def _field(label: str, page: int | None = 2, kind: str = "text", required: bool = True) -> Any:
    field: dict[str, Any] = {"label": label, "type": kind, "required": required, "options": []}
    return field if page is None else field | {"page": page}


FIELDS = [
    _field("Nom complet", page=1),
    _field("Niveau d'études", kind="select"),
    _field("Ville"),
    _field("J'accepte le traitement de mes données", kind="checkbox"),
    _field("Site web", required=False),
]
# As the page writes them: another case, no accent, the required mark, over two lines.
LABELS = "<label>NIVEAU\n D&rsquo;ETUDES * <input name='en'></label><label>Ville* <input></label>"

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
  scripting: {{executeScript: async ({{target, func, args = []}}) =>
    [{{result: await ask("run", [target.tabId, String(func), args])}}]}},
}};
"""  # noqa: E501
ROUND = """async () => {
  const { sendForms } = await import("/__extension/background/sends.js");
  await sendForms(fetch, chrome, () => new Promise((done) => setTimeout(done, 5)));
}"""


def _form(shown: str, then: str = f"location.href = '{SUCCESS}'") -> str:
    """A page of the site: what it shows, and what its one submit does once clicked."""
    return f"""<!doctype html><title>Brindille Logistique</title>
<form id="apply">{shown}<input name="reponse"><button>Envoyer</button></form>
<script>document.getElementById("apply").addEventListener("submit", async (event) => {{
  event.preventDefault();
  await fetch("/clicked", {{method: "POST"}});
  {then};
}});</script>"""


ERROR = "document.body.append('Ce champ est requis')"  # the site refuses, at the same address


class Chrome:
    """The candidate's tabs, by id, on pages of fictional sites, and the extension's worker."""

    def __init__(self, browser: Browser, client: TestClient, pages: dict[str, str]) -> None:
        self.clicks: list[str] = []
        self.tabs: dict[int, Page] = {}
        self.reported: dict[int, str] = {}  # the URL Chrome gives, when the page left it since
        self._client, self._pages = client, pages
        self._context = browser.new_context()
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

    def close(self) -> None:
        self._context.close()

    def _serve(self, route: Route) -> None:
        request, parts = route.request, urlsplit(route.request.url)
        if not request.url.startswith(APPLAI):
            if parts.path == "/clicked":
                self.clicks.append(request.headers["referer"])
            page = self._pages.get(request.url, "<h1>À bientôt</h1>")
            route.fulfill(content_type="text/html; charset=utf-8", body=page)
        elif parts.path.startswith("/__extension/"):
            file = EXTENSION_FILES / parts.path.removeprefix("/__extension/")
            kind = "text/javascript" if file.suffix == ".js" else "text/css"
            route.fulfill(content_type=kind, body=file.read_bytes())
        elif parts.path == "/__chrome/tabs":
            urls = {i: self.reported.get(i, page.url) for i, page in self.tabs.items()}
            there = {"groupId": 1, "status": "complete"}
            route.fulfill(json=[{"id": i, "url": url} | there for i, url in urls.items()])
        elif parts.path == "/__chrome/run":
            asked: list[Any] = json.loads(request.post_data or "")
            run = "([_, script, args]) => (0, eval)(`(${script})`)(...args)"
            try:
                route.fulfill(json=self.tabs[asked[0]].evaluate(run, asked))
            except Error:  # the page navigates meanwhile: Chrome rejects the script too
                route.fulfill(status=500)
        else:
            headers = EXTENSION | {"Content-Type": "application/json"}
            answer = self._client.request(
                request.method, parts.path, headers=headers, content=request.post_data_buffer
            )
            route.fulfill(status=answer.status_code, body=answer.content)


def _authorized(
    engine: Engine,
    client: TestClient,
    fields: Iterable[Any] = FIELDS,
    unread: list[Any] | None = None,
) -> int:
    """An application after final validation, filled in TAB, its send authorized."""
    offer_id = add_offer(engine, FORM, "Brindille Logistique")
    with Session(engine) as session, session.begin():
        app = Application(
            user_id=1,
            offer_id=offer_id,
            state="validated",
            form_url=FORM,
            form_fields=list(fields),
            unread_fields=unread,
            send_tab=TAB,
        )
        session.add(app)
        session.flush()
        app_id = app.id
    _authorize(client, app_id)
    return app_id


def _authorize(client: TestClient, app_id: int) -> None:
    assert client.post(f"/api/applications/{app_id}/authorize-send").status_code == 204


def _sent_from(
    client: TestClient, pages: dict[str, str], act: Callable[[Chrome], object]
) -> list[str]:
    """Act in Chrome on these pages, and return the addresses where the form was submitted."""

    def run(browser: Browser) -> list[str]:
        chrome = Chrome(browser, client, pages)
        try:
            act(chrome)
            return chrome.clicks
        finally:
            chrome.close()

    return run_in_chromium(run)


def _send_at(url: str, tab_id: int = TAB) -> Callable[[Chrome], None]:
    def act(chrome: Chrome) -> None:
        chrome.open(tab_id, url)
        chrome.send()

    return act


def _outcome(client: TestClient, app_id: int) -> tuple[str, str | None, bool]:
    review = client.get(f"/api/applications/{app_id}/review").json()
    return review["state"], review["send_error"], review["send_authorized"]


SENT = ("sent", None, False)
NO_TAB = ("validated", "send_no_tab", False)
NOT_CONFIRMED = ("validated", "send_not_confirmed", False)


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


def test_the_last_page_at_another_path_showing_its_labels_is_submitted_and_the_application_sent(
    engine: Engine, client: TestClient
):
    app_id = _authorized(engine, client)

    clicks = _sent_from(client, {SCREENING: _form(LABELS)}, _send_at(SCREENING))

    assert (clicks, _outcome(client, app_id)) == ([SCREENING], SENT)


@pytest.mark.parametrize(
    "shown",
    [
        "<label>Niveau d'études <input></label><label>Prénom <input></label>",
        "<label>Niveau d'études <input></label><label>Villefranche <input></label>",
        "<label>Niveau d'études <input></label><label hidden>Ville <input></label>",
        "<label>Niveau d'études <input></label><p style='visibility: hidden'>Ville</p>",
    ],
    ids=["missing", "part-of-a-word", "hidden", "invisible"],
)
def test_another_form_of_the_site_without_one_of_the_labels_is_never_clicked(
    engine: Engine, client: TestClient, shown: str
):
    app_id = _authorized(engine, client)

    clicks = _sent_from(client, {SCREENING: _form(shown)}, _send_at(SCREENING))

    assert (clicks, _outcome(client, app_id)) == ([], NO_TAB)


@pytest.mark.parametrize(
    "fields",
    [[], [_field("Ville", required=False)], [_field("*")]],
    ids=["no-field", "none-required", "no-word"],
)
def test_a_form_with_no_label_to_look_for_is_never_clicked_at_another_path(
    engine: Engine, client: TestClient, fields: list[Any]
):
    app_id = _authorized(engine, client, fields)

    clicks = _sent_from(client, {SCREENING: _form(LABELS)}, _send_at(SCREENING))

    assert (clicks, _outcome(client, app_id)) == ([], NO_TAB)


@pytest.mark.parametrize(
    ("tab_id", "url"),
    [
        (TAB, SCREENING.replace("jobs.", "carrieres.")),
        (TAB, SCREENING.replace("https:", "http:")),
        (OTHER_TAB, SCREENING),  # the last fill's tab is closed
        (OTHER_TAB, FORM),
    ],
    ids=["another-host", "no-longer-https", "another-tab", "another-tab-at-the-form"],
)
def test_a_tab_on_another_site_or_not_the_last_fills_is_never_clicked(
    engine: Engine, client: TestClient, tab_id: int, url: str
):
    app_id = _authorized(engine, client)

    clicks = _sent_from(client, {url: _form(LABELS)}, _send_at(url, tab_id))

    assert (clicks, _outcome(client, app_id)) == ([], NO_TAB)


def test_a_tab_at_the_forms_url_is_sent_without_looking_for_labels(
    engine: Engine, client: TestClient
):
    app_id = _authorized(engine, client)

    clicks = _sent_from(client, {f"{FORM}/": _form("<h1>Postuler</h1>")}, _send_at(f"{FORM}/"))

    assert (clicks, _outcome(client, app_id)) == ([f"{FORM}/"], SENT)


def test_a_tab_that_left_the_forms_url_for_another_form_before_the_click_is_not_clicked(
    engine: Engine, client: TestClient
):
    app_id = _authorized(engine, client)

    def act(chrome: Chrome) -> None:
        chrome.open(TAB, SCREENING)
        chrome.reported[TAB] = FORM  # where it was as the round began
        chrome.send()

    clicks = _sent_from(client, {SCREENING: _form("<label>Prénom <input></label>")}, act)

    assert (clicks, _outcome(client, app_id)) == ([], NO_TAB)


def test_a_page_that_stays_where_it_was_clicked_with_an_error_is_not_confirmed(
    engine: Engine, client: TestClient
):
    app_id = _authorized(engine, client)

    clicks = _sent_from(client, {SCREENING: _form(LABELS, ERROR)}, _send_at(SCREENING))

    assert (clicks, _outcome(client, app_id)) == ([SCREENING], NOT_CONFIRMED)


def test_a_form_sent_but_not_confirmed_is_not_clicked_again_by_a_second_authorization(
    engine: Engine, client: TestClient
):
    app_id = _authorized(engine, client)
    seen: list[Any] = []

    def act(chrome: Chrome) -> None:
        tab = chrome.open(TAB, SCREENING)
        chrome.send()
        seen.append(_outcome(client, app_id))
        tab.goto(SUCCESS)  # the site answered after the wait
        _authorize(client, app_id)
        chrome.send()

    # The confirmation's page still holds a form: a job alert's.
    pages = {SCREENING: _form(LABELS, ERROR), SUCCESS: _form("<h1>Merci</h1>")}
    clicks = _sent_from(client, pages, act)

    assert (clicks, seen, _outcome(client, app_id)) == ([SCREENING], [NOT_CONFIRMED], NO_TAB)


# Web components, as SmartRecruiters': a label two shadow roots deep, another one slotted twice.
IN_SHADOW_ROOTS = """<x-field name="Niveau d'études"></x-field><x-slotted><b>Ville</b></x-slotted>
<script>
const define = (name, html) => customElements.define(name, class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: "open"}).innerHTML = html(this); }
});
define("x-label", (el) => `<style>b {}</style>${el.getAttribute("name") ?? ""}<slot></slot>`);
define("x-field", (el) => `<div><x-label name="${el.getAttribute("name")}"></x-label></div>`);
define("x-slotted", () => "<x-label><slot></slot></x-label>");
</script>"""


def test_labels_are_found_in_nested_open_shadow_roots_and_through_a_slot(
    engine: Engine, client: TestClient
):
    app_id = _authorized(engine, client)

    clicks = _sent_from(client, {SCREENING: _form(IN_SHADOW_ROOTS)}, _send_at(SCREENING))

    assert (clicks, _outcome(client, app_id)) == ([SCREENING], SENT)


@pytest.mark.parametrize(
    ("shown", "expected"),
    [
        (LABELS, ((SCREENING,), SENT)),
        ("<label>Nom complet <input></label>", ((), NO_TAB)),  # page 1, its button « Suivant »
    ],
    ids=["last-page", "first-page"],
)
def test_a_form_read_up_to_page_one_is_known_by_the_last_page_the_filler_met(
    engine: Engine, client: TestClient, shown: str, expected: tuple[Any, Any]
):
    error = _field("Ancien employeur", page=3) | {"error": "Ce champ est requis"}
    app_id = _authorized(engine, client, FIELDS[:1], [*FIELDS[1:], error])

    clicks = _sent_from(client, {SCREENING: _form(shown)}, _send_at(SCREENING))

    assert (tuple(clicks), _outcome(client, app_id)) == expected


@pytest.mark.parametrize(
    ("fields", "labels"),
    [
        (FIELDS, ["Niveau d'études", "Ville"]),  # the last page's required ones, no checkbox
        (
            [_field("Nom", None), _field("CV", None, "file"), _field("Site", None, required=False)],
            ["Nom", "CV"],
        ),  # read at once: the whole form's
        (None, []),
    ],
    ids=["last-page", "whole-form", "not-read"],
)
def test_the_sends_give_the_labels_of_the_required_fields_of_the_forms_last_page(
    engine: Engine, client: TestClient, fields: list[Any] | None, labels: list[str]
):
    app_id = _authorized(engine, client)
    with Session(engine) as session, session.begin():
        session.get_one(Application, app_id).form_fields = fields

    sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    assert sends == [{"application_id": app_id, "url": FORM, "tab_id": TAB, "labels": labels}]
