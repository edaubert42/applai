"""The files the form_filler uploads (applai.form.form_filler), and whether a file a field
already holds is this application's.

A field already holding a file of the plan's name is taken as attached only on a fill again of
the same application, off LinkedIn: the site kept it from the earlier fill. LinkedIn's Easy
Apply keeps the CVs of every application, all under one name, and selects one (#1011): there,
and on a first fill, the form_filler uploads the plan's file. On LinkedIn it reports the date of
the CV card selected; one other than the candidate's day when the fill is stored is kept
(fill_cv_date), and Review blocks it: another application's CV.
"""

from datetime import date
from pathlib import Path
from typing import Any

from applai.form.filling import CV, FillingError, combined_pdf, file_path
from applai.models import Application
from applai.texts.cv import Lang
from applai.texts.drafting import COVER_LETTER
from applai.watch.details import on_linkedin

BOTH = "cv_and_letter"  # the file a field taking one file gets for the CV and the letter
# The date of the CV card LinkedIn selected, as the form_filler reports it.
CV_DATE: dict[str, Any] = {"type": ["string", "null"], "pattern": r"^\d{4}-\d{2}-\d{2}$"}


def easy_apply(form_url: str | None, offer_url: str) -> bool:
    """Whether the form opens from a LinkedIn offer, whose site keeps the CVs it was sent."""
    return form_url is None and on_linkedin(offer_url)


def filled_before(application: Application, offer_url: str) -> bool:
    """Whether a file a field holds is the application's earlier fill's: a fill again, off
    LinkedIn."""
    return application.fill_count > 0 and not easy_apply(application.form_url, offer_url)


def other_day(output: dict[str, Any], today: date) -> str | None:
    """The date of the CV card the form_filler reported, when it is not today's: any other
    text is another day's."""
    shown = output.get("cv_date")
    return None if shown in (None, today.isoformat()) else shown


def to_upload(
    data_dir: Path, application_id: int, plan: list[dict[str, Any]], letter_lang: Lang
) -> dict[str, tuple[Path, str]]:
    """The file and served name of each slot the plan attaches, a FillingError for one missing;
    and the CV's when the candidate has one, for a CV field on a page the form_reader did not
    reach."""
    found: dict[str, tuple[Path, str]] = {}
    for slot in sorted({a["value"] for a in plan if a["kind"] == "attach"}):
        file = file_path(data_dir, application_id, slot, letter_lang)
        if file is None:
            raise FillingError(f"No {slot} file.")
        found[slot] = file
    if CV not in found and (cv := file_path(data_dir, application_id, CV, letter_lang)) is not None:
        found[CV] = cv
    return found


def one_file(fields: list[dict[str, Any]], plan: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The plan with the CV and the letter of a field taking one file as one action, BOTH."""
    slots: dict[int, list[str]] = {}
    for action in plan:
        if action["kind"] == "attach":
            slots.setdefault(action["field"], []).append(action["value"])
    one = {i for i, held in slots.items() if len(held) > 1 and not fields[i].get("multiple")}
    held = [a for a in plan if a["kind"] == "attach" and a["field"] in one]
    return [{**a, "value": BOTH} if a in held and a["value"] == COVER_LETTER else a
            for a in plan if not (a in held and a["value"] == CV)]  # fmt: skip


def both(directory: Path, found: dict[str, tuple[Path, str]]) -> tuple[Path, str]:
    """The CV's pages then the letter's as one PDF, named for both, written in directory."""
    name = f"CV_{found[COVER_LETTER][1]}"
    (directory / "both").mkdir()
    target = directory / "both" / name
    combined_pdf(found[CV][0], found[COVER_LETTER][0], target)
    return target, name
