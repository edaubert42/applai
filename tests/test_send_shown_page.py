"""The extension sends the last fill's tab from the page it shows, on the form's site (#1334): at
another address than the form's URL, only when the page shows the labels of the form's last page.
The worker's own sendForms runs in Chromium beside the real app and a fictional site; only
chrome.* is stubbed, its executeScript run in the site's page."""

from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest
from extension_pages import EXTENSION
from fastapi.testclient import TestClient
from helpers import add_offer
from playwright.sync_api import Browser
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from worker_chrome import Chrome

from applai.models import Application
from applai.texts.pdf.printing import run_in_chromium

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


def _outcome(client: TestClient, app_id: int) -> tuple[str, str | None, bool]:
    review = client.get(f"/api/applications/{app_id}/review").json()
    return review["state"], review["send_error"], review["send_authorized"]


def _sent_at(
    url: str, page: str, engine: Engine, client: TestClient, tab_id: int = TAB, **filled: Any
) -> tuple[list[str], Any]:
    """One round with this page in the tab: where the form was submitted, and the outcome."""
    app_id = _authorized(engine, client, **filled)

    def act(chrome: Chrome) -> None:
        chrome.open(tab_id, url)
        chrome.send()

    return _sent_from(client, {url: page}, act), _outcome(client, app_id)


SENT = ("sent", None, False)
NO_TAB = ("validated", "send_no_tab", False)
NOT_CONFIRMED = ("validated", "send_not_confirmed", False)


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


def test_the_last_page_at_another_path_showing_its_labels_is_submitted_and_the_application_sent(
    engine: Engine, client: TestClient
):
    assert _sent_at(SCREENING, _form(LABELS), engine, client) == ([SCREENING], SENT)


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
    assert _sent_at(SCREENING, _form(shown), engine, client) == ([], NO_TAB)


@pytest.mark.parametrize(
    "fields",
    [[], [_field("Ville", required=False)], [_field("*")]],
    ids=["no-field", "none-required", "no-word"],
)
def test_a_form_with_no_label_to_look_for_is_never_clicked_at_another_path(
    engine: Engine, client: TestClient, fields: list[Any]
):
    assert _sent_at(SCREENING, _form(LABELS), engine, client, fields=fields) == ([], NO_TAB)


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
    assert _sent_at(url, _form(LABELS), engine, client, tab_id) == ([], NO_TAB)


def test_a_tab_at_the_forms_url_is_sent_without_looking_for_labels(
    engine: Engine, client: TestClient
):
    page = _form("<h1>Postuler</h1>")
    assert _sent_at(f"{FORM}/", page, engine, client) == ([f"{FORM}/"], SENT)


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
    page = _form(LABELS, ERROR)
    assert _sent_at(SCREENING, page, engine, client) == ([SCREENING], NOT_CONFIRMED)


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
    assert _sent_at(SCREENING, _form(IN_SHADOW_ROOTS), engine, client) == ([SCREENING], SENT)


@pytest.mark.parametrize(
    ("shown", "clicks", "outcome"),
    [
        (LABELS, 1, SENT),
        ("<label>Nom complet <input></label>", 0, NO_TAB),  # page 1, its button « Suivant »
    ],
    ids=["last-page", "first-page"],
)
def test_a_form_read_up_to_page_one_is_known_by_the_last_page_the_filler_met(
    engine: Engine, client: TestClient, shown: str, clicks: int, outcome: Any
):
    error = _field("Ancien employeur", page=3) | {"error": "Ce champ est requis"}
    unread = [*FIELDS[1:], error]

    sent = _sent_at(SCREENING, _form(shown), engine, client, fields=FIELDS[:1], unread=unread)

    assert sent == ([SCREENING] * clicks, outcome)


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
