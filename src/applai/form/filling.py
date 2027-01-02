"""Filling (« Remplissage »), its backend half: the fill plan the applAI extension carries out.

Once the candidate closes the answers gate, plan_fill() maps the form's fields to actions,
in the background (applai.api). Code maps what it knows (applai.form.code_fields: identity
fields from the profile, the phone's country code, links, consent boxes, the salary figure):
each checked answer (accepted, or as the candidate edited it) to its field, the CV and the
cover letter to file fields, both to a lone field taking several files, or asking for both, the
CV first (the form_filler gives a field taking one file a PDF of both); a letter
asked as a file is rendered as a one-page PDF laid out as a letter (applai.texts.letter), and a
letter that does not fit on one page fails Filling. The form's own choice fields with options
(select, radio, checkbox: applai.form.code_fields.choice_fields) get no action: the form_filler
agent picks them in the page (applai.form.form_filler), or on a form the extension read the
choice_picker, as it is planned (applai.texts.choice_picker). On a Workday form, with
workday.yaml in the data directory (applai.form.workday), code picks its rows, matched by each
field's Workday label: the skills and the first step's choices outside sections; the form_filler
picks each as written. On any form, a flat experience or education block (fields labelled
« Expérience : … » or « Formation : … », no section) is planned by code too: experience from
the CV source's first entry, education from workday.yaml's first school, its level the option
naming level 7 (Bac+5) or none, which the form reports missing (applai.texts.flat_blocks).
An add-another section's blocks are planned in applai.form.sections. With cv_sources in the
profile, the CV is rendered for the offer
(applai.texts.cv: its language, its contract, no photo) to the application's cv.pdf, tailored when
CV tailoring kept something (applai.texts.cv_tailoring), and a source's CV that fails its checks
fails Filling. The files' served names are in applai.form.fill_files. A file field asking
for the candidate's photo gets cv/photo.jpg; with no such file the field gets no action. A
failure is kept as the application's fill_error, for a retry by hand.
No action sends anything (ADR 0003): the extension fills, attaches, and reports
(applai.api.browser).
"""

from collections.abc import Callable
from contextlib import suppress
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.chrome.send_lock import LOCK_FAILED
from applai.database import hold_write_lock
from applai.form import sections
from applai.form.code_fields import FillAction, by_code, choice_fields, listed_fields, salary_fills
from applai.form.fill_files import CV_PDF, LETTER_PDF
from applai.form.fill_queue import planned_reports
from applai.form.sections import FillingError as FillingError  # plan_fill's, re-exported
from applai.form.workday import Entries, cv_entries, flat_plan, workday_rows
from applai.models import Application, DraftAnswer, Offer, StateChange
from applai.orchestrator import ApplicationState
from applai.profile import Profile, ProfileError, cv_file, load_profile
from applai.texts.capture import on_workday
from applai.texts.choice_picker import offer_known, pick_choices
from applai.texts.cv import CV_DIR, PHOTO_FILE, offer_language, render_cv
from applai.texts.cv_tailoring import chosen_source, tailored_pdf
from applai.texts.draft.answer import (
    COVER_LETTER,
    AnswerStatus,
)
from applai.texts.letter import render_letter
from applai.texts.pdf.cv_source import CvError, source_dump
from applai.watch.scan import Clock, local_now


def with_saved(
    fields: list[dict[str, Any]], plan: list[dict[str, Any]], saved: list[dict[str, Any]] | None
) -> tuple[list[dict[str, Any]], dict[int, tuple[str, str]]]:
    """The plan a copilot retry sends: each saved text (apply.copilot_send.save_edits) wins over the
    drafted one, matched as the n-th of its label; unsaved or empty keeps its action. With the
    plan, the overridden fields: index -> (drafted, saved)."""
    values: dict[str, list[Any]] = {}
    for page in saved or []:  # a later page's read of a label is fresher
        read: dict[str, list[Any]] = {}
        for field in page["fields"]:
            read.setdefault(field["label"], []).append(field.get("value"))
        values |= read
    overridden: dict[int, tuple[str, str]] = {}
    sent: list[dict[str, Any]] = []
    for action in plan:
        at: int = action["field"]
        label = fields[at]["label"]
        found = values.get(label, [])
        nth = sum(f["label"] == label for f in fields[:at])
        value = found[nth] if nth < len(found) else None
        if action["kind"] == "fill" and isinstance(value, str) and value.strip():
            if value != action["value"]:
                overridden[at] = (action["value"], value)
            action = {**action, "value": value}
        sent.append(action)
    return sent, overridden


def flat_actions(
    fields: list[dict[str, Any]],
    data_dir: Path,
    profile: Profile,
    offer: tuple[str, str | None, str | None],
    language: str | None,
) -> list[FillAction]:
    """The actions of a one-page form's flat experience and education blocks, on any site
    (flat_plan). A CV source that fails its checks gives none: the plan fails on it (write_cv)."""
    with suppress(CvError):
        planned = flat_plan(fields, data_dir, profile, offer, language, workday_rows(data_dir))
        return [
            FillAction(field=i, label=fields[i]["label"], kind=kind, value=value, alternatives=more)
            for i, (kind, value, more) in planned.items()
        ]
    return []


class _CvChecksFailed(FillingError):
    """In words for the extension's panel, shown as it is; fill_error keeps code."""

    def __init__(self, source: str, problems: list[str], codes: list[str]) -> None:
        super().__init__(f"The CV {source} fails its checks: " + "; ".join(problems))
        self.code = f"cv_checks_failed:{source}: " + "; ".join(codes)


def write_cv(
    database: Engine, data_dir: Path, application_id: int, profile: Profile,
    offer: tuple[str, str | None, str | None], language: str | None = None, strict: bool = False,
) -> None:  # fmt: skip
    """Render the CV of the offer's language, or of the one chosen in the extension, and of its
    contract to the application's cv.pdf: the one the candidate's choices tailored, else the
    source's, no photo. A CV that fails its checks is a failure, never a fallback to another CV;
    strict, never a fallback to the untailored CV or the contract's intro either (tailored_pdf)."""
    with Session(database) as session:
        contract_kept = session.get_one(Application, application_id).cv_contract
    chosen = chosen_source(data_dir, profile, *offer, language, contract_kept)
    pdf = tailored_pdf(database, data_dir, application_id, chosen, strict)
    if pdf is None:
        lang, source, contract = chosen
        rendered = render_cv(data_dir, lang, contract, source_file=source)
        if rendered.checks.problems:
            checks = rendered.checks
            raise _CvChecksFailed(source.name, checks.problems, checks.codes)
        pdf = rendered.pdf
    directory = data_dir / "applications" / str(application_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / CV_PDF).write_bytes(pdf)


# What a letter reads of its offer: company, title, description, language chosen, address, URL.
type LetterOffer = tuple[str, str, str | None, str | None, str | None, str]


def rendered_letter(profile: Profile, offer: LetterOffer, text: str, day: date) -> bytes:
    """The checked letter's PDF, in the offer's language or the one chosen in the extension,
    dated day. Raises FillingError for a letter over one page."""
    company, title, description, chosen, address, url = offer
    lang = offer_language(title, description, ("fr", "en"), chosen)
    rendered = render_letter(profile, company, title, description, text, lang, day, address, url)
    if rendered.checks.pages != 1:
        raise FillingError(f"The cover letter is {rendered.checks.pages} pages, expected 1: "
                           "shorten it.")  # fmt: skip
    return rendered.pdf


def _render_letter(
    data_dir: Path, application_id: int, profile: Profile,
    offer: LetterOffer, text: str, day: date,
    still_current: Callable[[], None],
) -> None:  # fmt: skip
    """Render the checked letter to the application's cover_letter.pdf, in the offer's language
    or the one chosen in the extension, dated day. A letter over one page is a failure: no PDF
    is kept."""
    pdf = rendered_letter(profile, offer, text, day)
    still_current()  # raises if a newer plan owns the letter: nothing is written over it
    directory = data_dir / "applications" / str(application_id)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / LETTER_PDF).write_bytes(pdf)


def plan_fill(
    runner: AgentRunner, database: Engine, data_dir: Path, application_id: int, profile: Profile,
    clock: Clock = local_now,
) -> list[FillAction]:  # fmt: skip
    """_plan, as a stage a takeover waits for: none begins while one is under way."""

    def keep(why: str) -> None:
        record_failure(database, application_id, why)

    with runner.stage("filling", application_id, keep):
        return _plan(runner, database, data_dir, application_id, profile, clock)


def _plan(
    runner: AgentRunner,
    database: Engine,
    data_dir: Path,
    application_id: int,
    profile: Profile,
    clock: Clock,
) -> list[FillAction]:
    """Plan an answers_checked application's fill, write its letter's PDF, store the plan.

    Any failure is raised and kept as its fill_error. No session is held while the agent runs.
    The letter is dated the day clock gives. The plan is stored only if the application has not
    moved since its answers were read: reopened and checked again (applai.api.form.reopen_answers),
    the later plan holds the edits.
    """
    with Session(database) as session:
        application = session.get_one(Application, application_id)
        if application.state != ApplicationState.ANSWERS_CHECKED:
            raise FillingError(f"Application {application_id} is {application.state}.")
        if application.copilot_taken_over_at is not None:  # the candidate alone fills it
            raise FillingError(f"Application {application_id} was taken over.")
        fields, offer_id = application.form_fields or [], application.offer_id
        offer = session.get_one(Offer, offer_id)
        offer_text = (offer.title, offer.description, offer.contract)
        language = application.copilot_language  # chosen in the extension, if any
        letter_offer = (offer.company, *offer_text[:2], language, offer.address, offer.url)
        known = offer_known(offer, profile.targets)
        checked = session.scalars(select(DraftAnswer).where(
            DraftAnswer.application_id == application_id,
            DraftAnswer.status.in_([AnswerStatus.ACCEPTED, AnswerStatus.EDITED])))  # fmt: skip
        answers = {a.field_index: (a.kind, a.edited_text or a.text) for a in checked}  # as checked
        cleared = frozenset(session.scalars(select(DraftAnswer.field_index).where(
            DraftAnswer.application_id == application_id,
            DraftAnswer.status == AnswerStatus.CLEARED)))  # fmt: skip
        read_at = _last_move(session, application_id)
        workday = on_workday(application.form_url or offer.url)
        code_read = application.code_read  # its choices are picked here (ADR 0019)
    picked: list[dict[str, Any]] | None = None
    try:
        rows = workday_rows(data_dir) if workday else None  # read first: refused, nothing moves
        (data_dir / "applications" / str(application_id) / LETTER_PDF).unlink(missing_ok=True)
        has_cv = profile.cv_sources is not None or cv_file(data_dir, profile) is not None
        has_photo = (data_dir / CV_DIR / PHOTO_FILE).is_file()
        actions = by_code(fields, answers, profile, has_cv, known.get("source"), cleared,
                          has_photo)  # fmt: skip
        actions += [
            FillAction(field=i, label=fields[i]["label"], kind="fill", value=figure)
            for i, figure in salary_fills(fields, profile.targets.salary, offer).items()
        ]
        chosen = listed_fields(fields, rows) if rows else {}
        actions = [a for a in actions if a.field not in chosen] + list(chosen.values())
        flat = flat_actions(fields, data_dir, profile, offer_text, language)
        actions += flat
        found = sections.found(fields, rows, profile.cv_sources)
        entries: Entries = {}
        if found.asked:
            source = chosen_source(data_dir, profile, *offer_text, language)[1]
            entries = cv_entries(source_dump(data_dir, source))
        if profile.cv_sources:
            (data_dir / "applications" / str(application_id) / CV_PDF).unlink(missing_ok=True)
            # rendered even when no action attaches it: the candidate opens it to attach by hand
            write_cv(database, data_dir, application_id, profile, offer_text, language)
        ids = (offer_id, application_id)
        to_fill, at, blocks = sections.plan(runner, database, ids, fields, found, entries)
        for action in actions:
            if action.kind == "attach" and action.value == COVER_LETTER:
                _render_letter(
                    data_dir,
                    application_id,
                    profile,
                    letter_offer,
                    answers[action.field][1],
                    clock().date(),
                    lambda: _check_not_moved(database, application_id, read_at),
                )
        actions = [action.model_copy(update={"field": at[action.field]}) for action in actions]
        actions += blocks
        if code_read:  # each pick is a "choose" action; a blank one, none
            left = choice_fields(
                to_fill, [action.model_dump(exclude_none=True) for action in actions]
            )
            choices = {i: to_fill[i] for i in left}
            picked = pick_choices(runner, database, data_dir, application_id, choices)
            actions += [
                FillAction(field=p["field"], label=p["label"], kind="choose", value=p["options"])
                for p in picked
                if p["options"]
            ]
        actions.sort(key=lambda action: action.field)
    except Exception as error:  # these messages hold no candidate data
        known = isinstance(error, AgentError | FillingError | CvError | ProfileError)
        with Session(database) as session, session.begin():
            hold_write_lock(session)  # a takeover that ended this plan is read, not written over
            if _last_move(session, application_id) == read_at:  # else a newer plan owns it
                why = error.code if isinstance(error, _CvChecksFailed) else str(error)
                _keep_failure(session, application_id, why if known else type(error).__name__)
        raise
    with Session(database) as session, session.begin():
        hold_write_lock(session)  # a report kept meanwhile is re-keyed, not lost
        application = session.get_one(Application, application_id)
        moved = _last_move(session, application_id) != read_at  # reopened and checked again
        if application.state != ApplicationState.ANSWERS_CHECKED or moved:
            raise _Moved(f"Application {application_id} moved while it was planned.")
        application.fill_plan = [action.model_dump(exclude_none=True) for action in actions]
        application.fill_fields = to_fill
        application.code_fill_reports = planned_reports(application)  # by the fields to fill
        if picked is not None:
            application.fill_choices = picked
        # the copilot tab to fill closed meanwhile: it stays said
        if application.copilot_at is None or application.fill_error != LOCK_FAILED:
            application.fill_error = None
    return actions


class _Moved(FillingError):
    """The application moved since its answers were read: this run's results are stale."""


def _check_not_moved(database: Engine, application_id: int, read_at: int | None) -> None:
    with Session(database) as session:
        if _last_move(session, application_id) != read_at:
            raise _Moved(f"Application {application_id} moved while it was planned.")


def _last_move(session: Session, application_id: int) -> int | None:
    """The id of the application's last state change: a plan is stored only if none came since
    its answers were read."""
    query = select(func.max(StateChange.id)).where(StateChange.application_id == application_id)
    return session.scalar(query)


def record_failure(database: Engine, application_id: int, error: str) -> None:
    """Keep why Filling failed on an application still answers_checked, and drop its plan."""
    with Session(database) as session, session.begin():
        hold_write_lock(session)
        _keep_failure(session, application_id, error)


def _keep_failure(session: Session, application_id: int, error: str) -> None:
    application = session.get_one(Application, application_id)
    taken = application.copilot_taken_over_at is not None  # it ended the plan: no failure
    if application.state == ApplicationState.ANSWERS_CHECKED and not taken:
        application.fill_error = error
        application.fill_plan = None  # an old plan is not offered after a failed re-plan
        application.fill_fields = None


def plan_in_background(
    database: Engine, data_dir: Path, runner: AgentRunner, application_id: int, clock: Clock
) -> None:
    """Plan the application's fill; a failure stays on it as its fill_error, for a retry."""
    try:
        profile = load_profile(data_dir)
    except ProfileError as error:  # its message holds no value of the profile
        record_failure(database, application_id, str(error))
        return
    with suppress(Exception):  # recorded by plan_fill
        plan_fill(runner, database, data_dir, application_id, profile, clock)
