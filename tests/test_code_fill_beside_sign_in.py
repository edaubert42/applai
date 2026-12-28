"""A page with a sign-in beside its application form (#1452): « Déjà inscrit » (e-mail, password)
and, below, « Sinon, inscrivez-vous en téléchargeant votre CV », whose file inputs the site hides
outside any form. On copilot it is a form, not a sign-in page (ADR 0020): the form_reader reads it.
The extension's own scripts run in Chromium beside the real app; the models are mocked."""

import json
from pathlib import Path
from typing import Any

from chrome_reading import CV, Chrome, form_read, get_application
from code_filling import (
    IDENTITY,
    TAB,
    URL,
    agent_names,
    code_fill_client,
    fill_actions,
    overlapping_calls,
    post_form,
    read_field,
    start_code_fill,
    state_moves,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from generated_letters import LETTER, judge_result, letter_result
from playwright.sync_api import Browser, sync_playwright
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from worker_chrome import Chrome as Worker

from applai.agents import AgentError, FailureKind
from applai.models import Application, DraftAnswer
from applai.texts import form_reader

SIGN_IN = [read_field("E-mail", "email"), read_field("Mot de passe", "password")]
LETTER_FILE: dict[str, Any] = {
    "label": "Lettre de motivation",
    "type": "file",
    "required": False,
    "options": [],
}
READ = form_read(CV, LETTER_FILE)
CAPTURED = ("created", "form_captured", "form_capture")

LOGIN = """<form><h2>Déjà inscrit</h2><label>E-mail <input type="email"></label>
  <label>Mot de passe <input type="password"></label>%s<button>Se connecter</button></form>"""
HIDDEN_FILES = """<div style="display: none"><input type="file" style="visibility: hidden">
  <input type="file" style="visibility: hidden"></div>"""
# The page in a shadow root, the first button's words slotted into it from the page.
PAGE = f"""<!doctype html><title>Northwind</title>
<button onclick="this.textContent = 'Google ouvert'">Continuer avec Google</button>
<x-page><span slot="choose">Choisir<br>un&nbsp;fichier</span></x-page>{HIDDEN_FILES}<script>
document.querySelector("x-page").attachShadow({{mode: "open"}}).innerHTML = `<style>p {{ color: red }}</style>
  {LOGIN % ""}<form><h2>Sinon, inscrivez-vous en téléchargeant votre CV</h2>
  <p>CV <button type="button"><style>i {{ color: red }}</style><slot name="choose"></slot></button></p>
  <p>Lettre de motivation <button type="button">Choisir un fichier</button></p>
  <button>Suivant</button></form>`;
</script>"""  # noqa: E501


def _beside(client: TestClient, aid: int, **read: Any) -> Any:
    """The extension's post of that page: only the sign-in form's fields are read."""
    return post_form(client, aid, SIGN_IN, file_beside_sign_in=True, **read)


def _drafted(*first: Any) -> Chrome:
    return Chrome(*first, letter_result(*LETTER), judge_result(True, True, True, True))


def _loop_answers(
    client: TestClient, aid: int, pages: dict[str, str]
) -> dict[str, tuple[bool, str]]:
    """The loop run once on each page, in turn: whether its first post says a file is asked for
    beside the sign-in, and applAI's answer. No page's Google control is clicked."""
    posted: dict[str, tuple[bool, str]] = {}
    request, name = client.request, ""

    def recording(method: str, url: str, **options: Any) -> Any:
        answer = request(method, url, **options)
        if url == f"/api/browser/code-fills/{aid}":
            said = json.loads(options["content"]).get("file_beside_sign_in", False)
            posted.setdefault(name, (said, answer.json()["answer"]))
        return answer

    def run(browser: Browser) -> None:
        nonlocal name
        site = dict[str, str]()
        chrome = Worker(browser, client, site)
        client.request = recording  # type: ignore[method-assign]
        try:
            for shown, html in pages.items():
                name, site[URL] = shown, html
                page = chrome.open(TAB, URL)
                chrome.code_fill(aid, TAB)
                assert page.get_by_text("Google ouvert").count() == 0
                page.close()
        finally:
            client.request = request  # type: ignore[method-assign]
            chrome.close()

    with sync_playwright() as playwright:  # not run_in_chromium's: Drafting prints the letter there
        run(playwright.chromium.launch())
    return posted


def test_a_form_beside_a_sign_in_is_read_by_the_form_reader_and_its_letter_is_drafted(
    tmp_path: Path, engine: Engine
):
    backend = _drafted(READ)

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        answers = _loop_answers(client, aid, {"page": PAGE})

    application = get_application(engine, aid)
    assert answers == {"page": (True, "agent")}
    assert (application.copilot_sign_in_at, application.copilot_google_at) == (None, None)
    assert application.form_fields == [CV, LETTER_FILE]
    assert state_moves(engine, aid).count(CAPTURED) == 1
    assert agent_names(backend)[:2] == ["form_reader", "drafting"]
    assert agent_names(backend).count("form_reader") == 1
    with Session(engine) as session:
        drafted = session.scalars(
            select(DraftAnswer.kind).where(DraftAnswer.application_id == aid)
        ).all()
    assert (drafted, application.draft_error) == (["cover_letter"], None)


def _file_form(control: str) -> str:
    return f"{LOGIN % ''}<form><p>{control}</p><button>Suivant</button></form>{HIDDEN_FILES}"


def _button(words: str) -> str:
    return _file_form(f'<button type="button">{words}</button>')


ASKED = {
    words: _button(words)
    for words in (
        "Choisir un fichier",
        "Choisissez un fichier (PDF, 5 Mo max)",
        "CHOISIR&nbsp;UN\nFICHIER",
        "Sélectionner un fichier",
        "+ Ajouter un CV",
        "Ajoutez votre C.V.",
        "Téléchargez votre CV",
        "Télécharger un fichier",
        "Déposer mon CV",
        "CV * : ajouter un fichier",
        "Choose file",
        "Upload your résumé",
        "Add a CV",
    )
} | {
    "a file input's label, in no form": f"""{LOGIN % ""}<label for="cv">Joindre un CV</label>
      <input id="cv" type="file" style="display: none">""",
    "no text, an aria-label": _file_form('<button type="button" aria-label="Upload CV">⬆</button>'),
    "a word hidden in the button": _button("<i style='display: none'>Envoi…</i> Choisir un CV"),
}


def test_a_control_whose_words_choose_add_or_upload_a_file_is_found_however_they_are_written(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        answers = _loop_answers(client, aid, ASKED)

    assert answers == dict.fromkeys(ASKED, (True, "agent"))


CHOOSE = '<button type="button">Choisir un fichier</button>'
STILL_SIGN_IN = {
    "a password alone": LOGIN % "",
    "an account creation": LOGIN % '<label>Confirmation <input type="password"></label>',
    "in the password's own form": LOGIN % CHOOSE + HIDDEN_FILES,
    "tied to the password's form": f"{(LOGIN % '').replace('<form>', '<form id=login>')}"
    '<button type="button" form="login">Choisir un fichier</button>',
    "a label of the password's form's file": f"""{LOGIN % '<input id="f" type="file" hidden>'}
      <label for="f">Choisir un fichier</label>""",
    "a password in no form": f'<input type="password" aria-label="Mot de passe">{CHOOSE}',
    "not drawn": _file_form(f'<span style="display: none">{CHOOSE}</span>'),
    "not visible": _file_form(f'<span style="visibility: hidden">{CHOOSE}</span>'),
    "aria-hidden": _file_form(f'<span aria-hidden="true">{CHOOSE}</span>'),
    "disabled": _file_form('<button type="button" disabled>Choisir un fichier</button>'),
    "a sentence": _file_form("Votre CV est conservé 2 ans. Choisir un fichier est facultatif."),
    "a link": _file_form('<a href="/cv">Ajouter un CV</a>'),
    "another field's label": _file_form("<label>Ajouter un CV <input></label>"),
    "a search": '<form><input type="search"><button>Rechercher</button></form>' + LOGIN % "",
    "a newsletter": f'{LOGIN % ""}<form><input type="email"><button>S\'inscrire</button></form>',
} | {
    words: _button(words)
    for words in (
        "Votre CV est conservé 2 ans",
        "Télécharger notre brochure",
        "Télécharger le fichier",
        "Télécharger un modèle de CV",
        "Télécharger un CV type",
        "Choose a resume template",
        "Ajouter un résumé",
        "Ajouter une alerte",
        "Choisir un filtre",
        "Comment ajouter un CV",
        "Ajouter un CV ?",
        "Ajouter un CV plus tard",
        "Se connecter pour déposer un CV",
        "Ajouter un CV à mon compte",
        "Continuer sans ajouter de CV",
        "Download your CV",
        "Upload",
        "<style>Choisir un fichier</style>Suivant",
        "<span style='display: none'>Choisir un fichier</span>Suivant",
    )
}


def test_a_sign_in_page_with_no_control_that_surely_asks_for_a_file_stays_one(
    tmp_path: Path, engine: Engine
):
    backend = Chrome()

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        answers = _loop_answers(client, aid, STILL_SIGN_IN)

    assert answers == dict.fromkeys(STILL_SIGN_IN, (False, "sign_in"))
    assert get_application(engine, aid).copilot_sign_in_at is not None
    assert agent_names(backend) == []


def test_an_application_told_to_sign_in_goes_on_at_the_next_read_that_says_a_file_is_asked_for(
    tmp_path: Path, engine: Engine
):
    backend = _drafted(READ)

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        old = post_form(client, aid, SIGN_IN)  # an older extension says nothing of the file
        told = get_application(engine, aid).copilot_sign_in_at
        read = _beside(client, aid, google_sign_in=True)

    application = get_application(engine, aid)
    assert (old.json()["answer"], told is not None) == ("sign_in", True)
    assert read.json() == {"answer": "agent", "actions": []}
    assert (application.copilot_sign_in_at, application.copilot_google_at) == (None, None)
    assert application.form_fields == [CV, LETTER_FILE]


def test_the_form_is_read_where_it_is_no_link_followed_once_its_url_step_ended(
    tmp_path: Path, engine: Engine
):
    backend = _drafted(READ)

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).form_url = None  # its URL step still runs
        waited = _beside(client, aid)
        started = agent_names(backend)
        read = _beside(client, aid, url=f"{URL}?etape=1", apply_href=f"{URL}/apply")

    assert (waited.json()["answer"], started) == ("wait", [])
    assert read.json() == {"answer": "agent", "actions": []}
    assert get_application(engine, aid).copilot_step_at is None
    assert agent_names(backend).count("form_reader") == 1


def test_two_overlapping_reads_of_a_form_beside_a_sign_in_start_one_form_reader(
    tmp_path: Path, engine: Engine
):
    backend = _drafted(READ)

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        answers = overlapping_calls(client, *[lambda: _beside(client, aid)] * 2)

    assert [answer.json()["answer"] for answer in answers] == ["agent", "agent"]
    assert agent_names(backend).count("form_reader") == 1
    assert state_moves(engine, aid).count(CAPTURED) == 1
    assert get_application(engine, aid).form_fields == [CV, LETTER_FILE]


def test_a_form_reader_that_fails_beside_a_sign_in_is_shown_and_only_a_retry_reads_again(
    tmp_path: Path, engine: Engine
):
    backend = _drafted(AgentError("form_reader", FailureKind.TIMEOUT), READ)

    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        _beside(client, aid)
        [row] = client.get("/api/applications").json()["in_progress"]
        failed = get_application(engine, aid)
        again = _beside(client, aid)  # the minute's alarm: no second run by itself
        ran = agent_names(backend)
        start_code_fill(client)  # « Réessayer »
        _beside(client, aid)

    assert row["form_agent_error"] == "form_agent_timeout"
    assert (failed.state, failed.form_fields, failed.copilot_sign_in_at) == ("created", None, None)
    assert (again.json()["answer"], ran) == ("agent", ["form_reader"])
    application = get_application(engine, aid)
    assert (application.form_agent_error, application.form_fields) == (None, [CV, LETTER_FILE])
    assert agent_names(backend).count("form_reader") == 2


def test_a_form_code_reads_beside_a_sign_in_is_filled_and_google_is_never_clicked(
    tmp_path: Path, engine: Engine
):
    """Its file inputs shown, readForm leaves the sign-in form out. Read later with the password,
    the candidate is told to sign in as before: agent would start nothing on a form code read."""
    google: dict[str, Any] = {"file_beside_sign_in": True, "google_sign_in": True}

    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        first = post_form(client, aid, **google)
        again = post_form(client, aid, **google)
        later = _beside(client, aid, google_sign_in=True)

    assert (fill_actions(first), fill_actions(again)) == (IDENTITY, IDENTITY)
    assert later.json()["answer"] == "sign_in"
    assert get_application(engine, aid).copilot_sign_in_at is not None


def test_the_reader_reads_the_form_beside_a_sign_in_and_touches_neither():
    prompt = " ".join(form_reader.SYSTEM_PROMPT.split())

    assert (
        "A password field beside an application form that needs no account is no sign-in" in prompt
    )
    assert "never type in the sign-in form" in prompt
    assert "click neither « Suivant » nor « Se connecter »" in prompt
