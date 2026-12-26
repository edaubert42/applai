"""A copilot form whose every field is in a shadow root, as SmartRecruiters' (#1416): code reads it,
fills it and reads it again as the candidate sends it. The extension's own worker, lock.js and page
scripts run in Chromium beside the real app, on a fictional form of web components; the models are
mocked. The page scripts alone: frontend/src/extension-shadow.test.ts."""

from collections.abc import Callable
from pathlib import Path

import pytest
from chrome_reading import Chrome as Models
from chrome_reading import get_application
from code_filling import (
    FILLED,
    TAB,
    URL,
    WHEN,
    WHEN_TEXT,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    start_code_fill,
    state_moves,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from playwright.sync_api import Browser, Page
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from worker_chrome import Chrome

from applai.models import Label, SendCorrection
from applai.texts.pdf.printing import run_in_chromium

# The country list is closed: its search box has no box on screen. The CV's input is behind its
# dropzone, labelled around it. « Envoyer » shows the site's confirmation, at the same address.
PAGE = """<!doctype html><title>Northwind</title><x-form></x-form><script>
const define = (name, html) => customElements.define(name, class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: "open"}).innerHTML = html; }
});
const label = "<style>label { color: red }</style><label for='input'><slot></slot><i>*</i></label>";
define("x-text", label + "<input id='input'>");
define("x-email", label + "<input id='input' type='email'>");
define("x-area", label + "<textarea id='input'></textarea>");
define("x-phone", `<button type="button">+33</button><ul style="display: none">
  <input type="search" placeholder="Rechercher un pays"><li>France</li></ul><input type="tel" required>`);
define("x-drop", "<input type='file' hidden><p>Choisissez un fichier</p>");
define("x-send", "<button type='button'><slot></slot></button>");
define("x-form", `<style>x-text { display: block }</style><h1>Data engineer</h1>
  <x-text>Prénom</x-text><x-text>Nom</x-text><x-email>E-mail</x-email>
  <x-phone aria-label="Téléphone"></x-phone>
  <label for="cv">CV *</label><x-drop id="cv"></x-drop>
  <x-area>Pourquoi Northwind ?</x-area><x-area>%s</x-area><x-send>Envoyer</x-send>`);
document.querySelector("x-form").shadowRoot.querySelector("x-send").addEventListener("click",
  () => document.body.append("Merci pour votre candidature"));
</script>""" % WHEN["label"]  # noqa: E501, UP031
SHOWN = [
    ("Prénom", "Jeanne"),
    ("Nom", "Dupont"),
    ("E-mail", "jeanne.dupont@example.org"),
    ("Téléphone", "+33 6 00 00 00 00"),
    ("CV", "CV_Jeanne_Dupont.pdf"),
    ("Pourquoi Northwind ?", WHY_TEXT),
    (WHEN["label"], WHEN_TEXT),
]


def _filled_then_sent(client: TestClient, aid: int, edit: Callable[[Page], None]) -> None:
    """Code fills the tab until it stops; the candidate edits the page, then clicks « Envoyer »."""

    def run(browser: Browser) -> None:
        chrome = Chrome(browser, client, {URL: PAGE})
        try:
            page = chrome.open(TAB, URL)
            chrome.code_fill(aid, TAB)
            assert page.locator("input[type=search]").input_value() == ""
            page.wait_for_function("applaiSendLock.state === 'reads' && applaiSendLock.readForm")
            edit(page)
            with page.expect_response("**/__chrome/message"):  # answered once the send is posted
                page.get_by_role("button", name="Envoyer").click()
        finally:
            chrome.close()

    run_in_chromium(run)


@pytest.mark.parametrize(
    ("corrections", "decisions"),
    [
        ([], ["accepted", "accepted"]),
        ([(WHEN["label"], WHEN_TEXT, "")], ["accepted", "edited"]),
    ],
    ids=["nothing-changed", "one-emptied"],
)
def test_a_form_in_shadow_roots_is_filled_by_code_and_its_send_records_what_the_candidate_changed(
    tmp_path: Path, engine: Engine, corrections: list[tuple[str, str, str]], decisions: list[str]
):
    models = Models(*drafted_answers())  # Review finds no result: it fails, after its one start

    def edit(page: Page) -> None:
        if corrections:
            page.locator("textarea").last.fill("")

    with code_fill_client(tmp_path, models) as client:
        aid = start_code_fill(client)
        _filled_then_sent(client, aid, edit)

    application = get_application(engine, aid)
    fields = application.form_fields or []
    filled = [f["value"] or f["file"][0] for f in application.filled_fields or []]
    assert list(zip([f["label"] for f in fields], filled, strict=True)) == SHOWN
    assert all(field["required"] for field in fields)
    assert state_moves(engine, aid).count(FILLED) == 1
    assert agent_names(models) == ["drafting", "drafting_judge", "review"]  # no form_reader
    assert (application.state, application.send_read_error) == ("sent", None)
    with Session(engine) as session:
        changed = session.scalars(select(SendCorrection)).all()
        labels = select(Label.decision).where(Label.answer_id.is_not(None)).order_by(Label.id)
        assert [(c.label, c.filled, c.sent) for c in changed] == corrections
        assert list(session.scalars(labels)) == decisions
