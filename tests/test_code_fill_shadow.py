"""A copilot form whose every field is in a shadow root, as SmartRecruiters' (#1416), read, filled
and read again at the send by the extension's own scripts, in Chromium beside the real app; the
models are mocked. The page scripts alone: frontend/src/extension-shadow.test.ts."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import Chrome as Models
from chrome_reading import get_application
from code_filling import (
    FILLED,
    IDENTITY,
    PLANNED,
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
define("x-title", "<style>h3 { color: red }</style><h3><slot></slot></h3>");
define("x-zone", "<label><input type='file' hidden>Choisissez un fichier ou déposez-le ici</label>");
define("x-send", "<button type='button'><slot></slot></button>");
define("x-form", `<style>x-text { display: block }</style><h1>Data engineer</h1>
  <x-text>Prénom</x-text><x-text>Nom</x-text><x-email>E-mail</x-email>
  <x-phone aria-label="Téléphone"></x-phone>
  <label for="cv">CV *</label><x-drop id="cv"></x-drop>
  <x-area>Pourquoi Northwind ?</x-area><x-area>%s</x-area><x-send>Envoyer</x-send>`);
document.querySelector("x-form").shadowRoot.querySelector("x-send").addEventListener("click",
  () => document.body.append("Merci pour votre candidature"));
</script>""" % WHEN["label"]  # noqa: E501, UP031
# Two file inputs alike but for their block's heading. The first, an import that rewrites the form
# from the CV, takes the phone's place: every other field keeps its index.
ZONE = "<div><x-title>%s</x-title><x-zone></x-zone></div>"
TWO_ZONES = PAGE.replace(
    '<x-phone aria-label="Téléphone"></x-phone>', ZONE % "Postulez facilement"
).replace('<label for="cv">CV *</label><x-drop id="cv"></x-drop>', ZONE % "CV *")
VALUES = [value for *_, value in IDENTITY] + ["CV_Jeanne_Dupont.pdf", WHY_TEXT, WHEN_TEXT]


def _filled_then_sent(
    client: TestClient, aid: int, edit: Callable[[Page], None], html: str = PAGE
) -> None:
    """Code fills the tab until it stops; the candidate edits the page, then clicks « Envoyer »."""

    def run(browser: Browser) -> None:
        chrome = Chrome(browser, client, {URL: html})
        try:
            page = chrome.open(TAB, URL)
            chrome.code_fill(aid, TAB)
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
        assert page.locator("input[type=search]").input_value() == ""
        if corrections:
            page.locator("textarea").last.fill("")

    with code_fill_client(tmp_path, models) as client:
        aid = start_code_fill(client)
        _filled_then_sent(client, aid, edit)

    application = get_application(engine, aid)
    read = [{k: v for k, v in field.items() if v is not None} for field in PLANNED]
    assert application.form_fields == read
    assert [f["value"] or f["file"][0] for f in application.filled_fields or []] == VALUES
    assert state_moves(engine, aid).count(FILLED) == 1
    assert agent_names(models) == ["drafting", "drafting_judge", "review"]  # no form_reader
    assert (application.state, application.send_read_error) == ("sent", None)
    with Session(engine) as session:
        changed = session.scalars(select(SendCorrection)).all()
        labels = select(Label.decision).where(Label.answer_id.is_not(None)).order_by(Label.id)
        assert [(c.label, c.filled, c.sent) for c in changed] == corrections
        assert list(session.scalars(labels)) == decisions


# The same form, its labels and headings drawn after its fields, as SmartRecruiters' (#1446).
LABELS_LATE = """<script>
const named = [...document.querySelector("x-form").shadowRoot.querySelectorAll(
  "x-text, x-email, x-area, x-title")].map((el) => [el, el.textContent]);
for (const [el] of named) el.textContent = "";
window.draw = () => { for (const [el, text] of named) el.textContent = text; };
</script>"""


def test_fields_drawn_before_their_labels_are_captured_once_named_and_the_cv_skips_the_import(
    tmp_path: Path, engine: Engine
):
    posted: list[tuple[bool, list[str], str]] = []
    attached: list[list[str]] = []

    with code_fill_client(tmp_path, Models(*drafted_answers())) as client:
        aid = start_code_fill(client)
        request = client.request

        def run(browser: Browser) -> None:
            chrome = Chrome(browser, client, {URL: TWO_ZONES + LABELS_LATE})
            page = chrome.open(TAB, URL)

            def recording(method: str, url: str, **options: Any) -> Any:
                answer = request(method, url, **options)
                if url == f"/api/browser/code-fills/{aid}":
                    body = json.loads(options["content"])
                    labels = [field["label"] for field in body["fields"]]
                    posted.append((body.get("unnamed", False), labels, answer.json()["answer"]))
                    page.evaluate("draw()")  # the labels come after the first read
                return answer

            client.request = recording  # type: ignore[method-assign]
            try:
                chrome.code_fill(aid, TAB)
                names = "inputs => inputs.map((input) => [...input.files].map((file) => file.name))"
                attached.extend(page.locator("input[type=file]").evaluate_all(names))
            finally:
                chrome.close()

        run_in_chromium(run)

    zone = "Choisissez un fichier ou déposez-le ici"
    early = ["text", "text", "email", zone, zone, "textarea", "textarea"]
    named = ["Prénom", "Nom", "E-mail", "Postulez facilement", "CV", "Pourquoi Northwind ?"]
    assert posted[0] == (True, early, "wait")
    assert posted[1] == (False, [*named, WHEN["label"]], "fill")
    assert attached == [[], ["CV_Jeanne_Dupont.pdf"]]
    stored = get_application(engine, aid).form_fields or []
    assert [field["label"] for field in stored] == [*named, WHEN["label"]]


def test_the_cv_goes_to_the_file_input_under_the_cv_heading_and_nothing_to_the_import(
    tmp_path: Path, engine: Engine
):
    attached: list[list[str]] = []

    def edit(page: Page) -> None:
        names = "inputs => inputs.map((input) => [...input.files].map((file) => file.name))"
        attached.extend(page.locator("input[type=file]").evaluate_all(names))

    with code_fill_client(tmp_path, Models(*drafted_answers())) as client:
        aid = start_code_fill(client)
        _filled_then_sent(client, aid, edit, TWO_ZONES)

    application = get_application(engine, aid)
    files = [field for field in application.form_fields or [] if field["type"] == "file"]
    read = [(field["label"], field["required"]) for field in files]
    assert read == [("Postulez facilement", False), ("CV", True)]
    assert attached == [[], ["CV_Jeanne_Dupont.pdf"]]
    assert (application.state, application.send_read_error) == ("sent", None)
