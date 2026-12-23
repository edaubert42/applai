"""The files the form_filler uploads (applai.form.form_filler), and whether a file a field
already holds is this application's: only on a fill again off the sites that keep the CVs of
every application under one name and select one (keeps_cvs: LinkedIn's Easy Apply, a form that
lists them, as Welcome to the Jungle's). There the form_filler reports the date of the CV card
selected; one other than the candidate's day when the fill is stored is kept (fill_cv_date), and
Review blocks it: another application's CV.

What each slot is, and the name it is served under (file_path): the CV is named
CV_<first>_<last>.pdf, the letter Lettre_de_motivation_<first>_<last>.pdf, or Cover_letter_...
in English. A file field asking for the candidate's photo gets cv/photo.jpg, served as
Photo_<first>_<last>.jpg.
"""

import re
from datetime import date
from pathlib import Path
from typing import Any, Literal

from pypdf import PdfReader, PdfWriter

from applai.models import Application, Offer
from applai.profile import cv_file, load_profile
from applai.texts.cv import CV_DIR, PHOTO_FILE, Lang, cv_name, offer_language
from applai.texts.draft.answer import COVER_LETTER
from applai.watch.details import on_linkedin

CV = "cv"  # the file slots: CV, COVER_LETTER and PHOTO (file_path, the form_filler's uploads)
PHOTO = "photo"
type Slot = Literal["cv", "cover_letter", "photo"]
LETTER_PDF = "cover_letter.pdf"  # in the application's directory
LETTER_PREFIX: dict[Lang, str] = {"fr": "Lettre_de_motivation", "en": "Cover_letter"}  # served
CV_PDF = "cv.pdf"  # likewise, when the profile has cv_sources
SCREENSHOT = "filled.png"  # likewise, written with each fill the form_filler stores

# The date of the CV card the site selected, as the form_filler reports it.
CV_DATE: dict[str, Any] = {"type": ["string", "null"], "pattern": r"^\d{4}-\d{2}-\d{2}$"}

_KEPT_FILE = re.compile(r"\w\.(pdf|docx?|odt|rtf)\b", re.IGNORECASE)  # its name, in an option

# For a file input no tool finds, in a shadow root (SmartRecruiters): the file is uploaded to an
# input added to the page, then copied, INDEX being the field's place in the list. Without a file
# uploaded, the field keeps what it holds.
_FILE_INPUTS = """(() => {
const inputs = [], added = document.getElementById("applai-file");
const walk = (root) => root.querySelectorAll("*").forEach((el) => {
  if (el.matches("input[type=file]") && el !== added) inputs.push(el);
  if (el.shadowRoot) walk(el.shadowRoot);
});
walk(document);
added?.remove();
"""
LIST_FILE_INPUTS = f"""{_FILE_INPUTS}const file = document.createElement("input");
Object.assign(file, {{type: "file", id: "applai-file", ariaLabel: "applai file", multiple: true}});
document.body.prepend(file);
const around = (el) => {{
  const blocks = [];
  for (let at = el; at; at = at.parentElement ?? at.getRootNode().host) blocks.push(at);
  return blocks;
}};
const textOf = (node) => {{ // through slots and shadow roots
  if (node.nodeType === Node.TEXT_NODE) return node.data;
  if (["style", "script"].includes(node.localName)) return "";
  const slotted = node.localName === "slot" ? node.assignedNodes() : [];
  const inside = slotted.length ? slotted : (node.shadowRoot ?? node).childNodes;
  return [...inside].map(textOf).join(" ");
}};
return inputs.map((el, i) => {{ // the text of the largest block that holds no other file input
  const others = new Set(inputs.filter((one) => one !== el).flatMap(around));
  const own = around(el).filter((block) => !others.has(block)).at(-1);
  return i + ": " + textOf(own).replace(/\\s+/g, " ").trim().slice(0, 200);
}}).join(" ## ");
}})();"""
COPY_FILES = f"""{_FILE_INPUTS}if (!added?.files.length) return "no file uploaded";
const files = new DataTransfer();
for (const file of added.files) files.items.add(file);
inputs[INDEX].files = files.files;
for (const type of ["input", "change"])
  inputs[INDEX].dispatchEvent(new Event(type, {{bubbles: true, composed: true}}));
return "copied";
}})();"""


def easy_apply(form_url: str | None, offer_url: str) -> bool:
    """Whether the form opens from a LinkedIn offer, whose site keeps the CVs it was sent."""
    return form_url is None and on_linkedin(offer_url)


def lists_cvs(field: dict[str, Any]) -> bool:
    """Whether a field offers the files the site keeps: other applications', never a pick."""
    options: list[str] = field.get("options") or []
    return any(_KEPT_FILE.search(option) for option in options)


def keeps_cvs(application: Application, offer_url: str) -> bool:
    """Whether the form, its pages met while filling too, can select another application's CV."""
    fields = [*application.fields_to_fill, *(application.unread_fields or [])]
    return easy_apply(application.form_url, offer_url) or any(map(lists_cvs, fields))


def filled_before(application: Application, offer_url: str, data_dir: Path) -> bool:
    """Whether a file a field holds is the application's earlier fill's: a fill again, on a site
    that keeps no other application's CV, its letter and CV not rendered again since that fill
    (its screenshot): the page would keep the old one."""
    if application.fill_count == 0 or keeps_cvs(application, offer_url):
        return False
    directory = data_dir / "applications" / str(application.id)
    if not (shot := directory / SCREENSHOT).is_file():
        return True  # code's own fill
    files = [file for name in (CV_PDF, LETTER_PDF) if (file := directory / name).is_file()]
    return all(file.stat().st_mtime_ns <= shot.stat().st_mtime_ns for file in files)


def written(files: dict[str, tuple[Path, str]]) -> dict[str, int]:
    """When each file of to_upload was last written: at another time, it is another file."""
    return {slot: path.stat().st_mtime_ns for slot, (path, _) in files.items()}


def other_day(
    application: Application, offer_url: str, output: dict[str, Any], today: date
) -> str | None:
    """The date of the CV card the form_filler reported, when it is not today's: any other
    text is another day's. None on a form that keeps no CV (keeps_cvs)."""
    shown = output.get("cv_date") if keeps_cvs(application, offer_url) else None
    return None if shown in (None, today.isoformat()) else shown


def to_upload(
    data_dir: Path, application_id: int, plan: list[dict[str, Any]], letter_lang: Lang
) -> dict[str, tuple[Path, str]]:
    """The file and served name of each slot the plan attaches, a FileNotFoundError for one missing;
    and the CV's when the candidate has one, for a CV field on a page the form_reader did not
    reach."""
    found: dict[str, tuple[Path, str]] = {}
    for slot in sorted({a["value"] for a in plan if a["kind"] == "attach"}):
        file = file_path(data_dir, application_id, slot, letter_lang)
        if file is None:
            raise FileNotFoundError(f"No {slot} file.")
        found[slot] = file
    if CV not in found and (cv := file_path(data_dir, application_id, CV, letter_lang)) is not None:
        found[CV] = cv
    return found


def both(directory: Path, found: dict[str, tuple[Path, str]]) -> tuple[Path, str]:
    """The CV's pages then the letter's as one PDF, named for both, written in directory."""
    name = f"CV_{found[COVER_LETTER][1]}"
    (directory / "both").mkdir()
    target = directory / "both" / name
    combined_pdf(found[CV][0], found[COVER_LETTER][0], target)
    return target, name


def combined_pdf(cv: Path, letter: Path, target: Path) -> None:
    """Write the CV's pages then the letter's to target, one PDF."""
    writer = PdfWriter()
    for source in (cv, letter):
        writer.append(PdfReader(source))
    with target.open("wb") as written:
        writer.write(written)


def letter_language(offer: Offer, application: Application) -> Lang:
    """The language the application's letter is laid out in: the one chosen in the extension,
    else the offer's."""
    return offer_language(
        offer.title, offer.description, ("fr", "en"), application.copilot_language
    )


def file_path(
    data_dir: Path, application_id: int, slot: Slot, letter_lang: Lang
) -> tuple[Path, str] | None:
    """The file of a slot with its name: the CV, the application's cover letter PDF, or the photo.

    The CV is the one rendered for the application, or the profile's fixed one. All are
    named after the candidate: CV_<first>_<last>.pdf, the letter's by its language
    (letter_lang): Lettre_de_motivation_<first>_<last>.pdf or Cover_letter_<first>_<last>.pdf,
    and Photo_<first>_<last>.jpg for cv/photo.jpg.
    """
    directory = data_dir / "applications" / str(application_id)
    profile = load_profile(data_dir)
    if slot == PHOTO:
        path = data_dir / CV_DIR / PHOTO_FILE
        name = cv_name(profile.identity, "Photo").removesuffix(".pdf") + ".jpg"
        return (path, name) if path.is_file() else None
    if slot == CV:
        path = directory / CV_PDF if profile.cv_sources else cv_file(data_dir, profile)
        return (path, cv_name(profile.identity)) if path and path.is_file() else None
    path = directory / LETTER_PDF
    return (path, cv_name(profile.identity, LETTER_PREFIX[letter_lang])) if path.is_file() else None
