"""The extension's side panel for tools/screenshot.py: the real extension/panel.html of a checkout,
opened in Chromium on a fictional application, with neither applAI nor Chrome behind it.

The extension's files are served on a made-up origin and applAI's replies (REPLIES, the shape of
applai.apply.copilot_status, applai.texts.correct and applai.apply.copilot_infos) on its address;
any other request is refused. chrome.* is stubbed: the copilot tab's page is a form kept in an
iframe attached out of sight (readForm lists only the fields a page shows), and what the panel runs
in the page runs there from its source alone, as Chrome does. The data is the fictional candidate's.
"""

import json
from pathlib import Path
from typing import Any

from playwright.sync_api import Error, Page, Route, ViewportSize

_VIEWPORT = ViewportSize(width=356, height=900)  # the panel's width in Chrome
_ORIGIN, _APPLAI = "https://panel.example.org", "http://127.0.0.1:8000"
_TITLE, _CV, _LETTER_PDF = "Data engineer", "CV_Jeanne_Dupont.pdf", "Lettre_Jeanne_Dupont.pdf"
_INTRO = "Data engineer depuis six ans, je construis des pipelines fiables pour la logistique."
_WHY = (
    "Brightlake traite les données de mille capteurs : c'est l'échelle qui m'intéresse.\n\n"
    "Chez Ventolune Énergie, j'ai ramené le pipeline de nuit de 6 heures à 40 minutes."
)
_PROJECT = "La prévision des délais de livraison, utilisée par 120 entrepôts."
_LETTER = (
    "Madame, Monsieur,\n\nVotre offre de Data engineer correspond à mon parcours.\n\n"
    "Je serais ravie d'en parler avec vous.\n\nJeanne Dupont"
)


def _answer(number: int, kind: str, label: str, text: str) -> dict[str, Any]:
    return {"id": number, "kind": kind, "label": label, "text": text, "edited_text": None}


def _file(slot: str, name: str) -> dict[str, Any]:
    url = f"/api/applications/42/files/{slot}"
    return {"slot": slot, "name": name, "url": url, "warning": None, "attached": True}


_ANSWERS = [
    _answer(1, "question", "Pourquoi Brightlake ?", _WHY),
    _answer(2, "question", "Un projet dont vous êtes fière ?", _PROJECT),
    _answer(3, "cover_letter", "Lettre de motivation", _LETTER),
]
_FILES = [_file("cv", _CV), _file("cover_letter", _LETTER_PDF)]
_REWORD = "Pipeline de nuit ramené de 6 heures à 40 minutes."
_CV_CHANGES = [
    {"op": "intro", "status": "accepted"},
    {"op": "reorder", "status": "accepted", "new_items": ["Python", "Airflow", "SQL"]},
    {"op": "reword", "status": "accepted", "new_text": _REWORD, "edited_text": None},
]
_INFOS = [
    ("identity", "first_name", "Jeanne"),
    ("identity", "last_name", "Dupont"),
    ("identity", "email", "jeanne.dupont@example.org"),
    ("identity", "phone", "+33 6 00 00 00 00"),
    ("identity", "city", "Lyon"),
    ("base_answers", "availability", "Disponible sous un mois."),
    ("application", "salary", "52000"),
    ("application", "cv_title_line", _TITLE),
]
REPLIES: dict[str, Any] = {  # what the panel reads of each, no failure
    "/api/browser/copilot": {
        "application_id": 42,
        "state": "filled",
        "language": "fr",
        "location": "Lyon",
        "work_mode": "hybrid",
        "contract": "CDI",
        "files": _FILES,
        "filled": 6,
        "cv_title_line": _TITLE,
        "cv_intro": _INTRO,
        "contact": {
            "state": "found",
            "checking": False,
            "company": "Brightlake",
            "contact": {
                "sure": True,
                "person": "Camille Martin",
                "on": "2026-12-22",
                "quote": "Seriez-vous disponible jeudi pour un premier appel ?",
            },
        },
    },
    "/api/applications/42/draft": {
        "title": _TITLE,
        "company": "Brightlake",
        "answers": _ANSWERS,
        "cv_headline": _TITLE,
        "cv_warning": None,
        "cv_changes": _CV_CHANGES,
    },
    "/api/browser/copilot/42/infos": [
        {"group": group, "key": key, "value": value} for group, key, value in _INFOS
    ],
}
_PDFS = {file["url"] for file in _FILES}

# The form as the fill left it: one answer edited there, one required field empty.
_FORM = f"""<form>
<label for="name">Nom complet</label><input id="name" required value="Jeanne Dupont">
<label for="email">E-mail</label><input id="email" required value="jeanne.dupont@example.org">
<label for="start">Date de disponibilité</label><input id="start" required>
<label for="cv">CV</label><input id="cv" type="file" required>
<label for="why">Pourquoi Brightlake ?</label><textarea id="why">{_WHY}</textarea>
<label for="project">Un projet dont vous êtes fière ?</label>
<textarea id="project">{_PROJECT} J'en ai écrit le modèle.</textarea>
<label for="letter">Lettre de motivation</label><textarea id="letter">{_LETTER}</textarea>
</form>"""
_STUB = """
if (window === top) {
  let page = null;
  const opened = () => page ??= new Promise((resolve) => {
    const frame = document.createElement("iframe");
    frame.style.cssText = "position: fixed; left: -2000px; width: 800px; height: 600px";
    frame.srcdoc = FORM;
    frame.onload = () => {
      const { DataTransfer, File } = frame.contentWindow, held = new DataTransfer();
      held.items.add(new File(["%PDF-1.7"], CV));
      frame.contentDocument.getElementById("cv").files = held.files;
      resolve(frame.contentWindow);
    };
    document.body.append(frame);
  });
  const event = { addListener() {} }, tab = { id: 7, url: "https://jobs.example.org/brightlake" };
  const session = { get: async () => ({}), set: async () => {}, remove: async () => {} };
  const executeScript = async ({ func, args = [] }) =>
    [{ result: await (await opened()).eval(`(${func})`)(...args) }];
  globalThis.chrome = {
    runtime: { getManifest: () => ({ version: "0.0.0" }), sendMessage: async () => null },
    tabs: { query: async () => [tab], onActivated: event, onUpdated: event },
    storage: { session, local: { get: async () => ({}) }, onChanged: event }, // no tab is locked
    scripting: { executeScript },
  };
}
"""
# Each screen: the overview's button that opens it (none: the overview), a text it shows once drawn.
SCREENS = {
    "panel": (None, "Pour toi"),
    "panel-cv": (_CV, "Ce qui a changé pour cette offre"),
    "panel-infos": ("Mes infos", "Contact"),
    "panel-answer": (_ANSWERS[0]["label"], "Identique à la page"),
}


def _serve(route: Route, extension: Path) -> None:
    url = route.request.url.split("?")[0]
    file = extension / url.removeprefix(f"{_ORIGIN}/")
    path = url.removeprefix(_APPLAI) if route.request.method == "GET" else ""
    if url.startswith(f"{_ORIGIN}/") and file.is_file():
        route.fulfill(path=file)
    elif path in REPLIES:
        route.fulfill(json=REPLIES[path])
    elif path in _PDFS:
        route.fulfill(body=b"%PDF-1.7", content_type="application/pdf")
    else:
        route.abort()


def open_panel(page: Page, root: Path, screen: str) -> None:
    """Open the panel of root's extension on screen. Raises RuntimeError when the panel raises a
    page error, and Playwright's Error when the screen does not show."""
    errors: list[object] = []
    page.set_viewport_size(_VIEWPORT)
    page.on("pageerror", lambda error: errors.append(error))
    page.route("**/*", lambda route: _serve(route, root / "extension"))
    page.add_init_script(f"{{ const FORM = {json.dumps(_FORM)}, CV = {json.dumps(_CV)};{_STUB} }}")
    row, shown = SCREENS[screen]
    try:
        page.goto(f"{_ORIGIN}/panel.html", wait_until="domcontentloaded")
        page.get_by_text("Pour toi", exact=True).wait_for()  # drawn once the form is read
        if row is not None:
            page.get_by_role("button", name=row).first.click()
        page.get_by_text(shown, exact=True).wait_for()
    except Error:
        if not errors:
            raise
    if errors:
        raise RuntimeError(f"page error: {errors[0]}")
