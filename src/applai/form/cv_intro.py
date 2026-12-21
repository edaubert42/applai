"""The CV's intro on copilot (#1236): the candidate's own words, shown and edited, as its title line
(applai.form.cv_headline).

edit() stores the candidate's intro as the intro change's edited_text, its status edited; with no
intro change, one is made, its old_text (and new_text: nothing was drafted) the contract's intro.
The text cites no fact, as an answer the candidate edits: the judge does not read it, and only
the one-page rule holds. One correction label at the CV's level keeps its diff against the intro
the CV held. Under Drafting's lock, refused past drafted while copilot's CV tailoring runs; past
drafted, cv.pdf is rendered again strictly (applai.texts.cv_tailoring.tailored_pdf): a CV the
intro takes over one page, or a render that fails, puts the intro back and drops its label, the
old cv.pdf kept. Drafted, the plan renders it, and the tailoring « Rouvrir » runs keeps it
(applai.texts.cv_tailoring.store). The same intro posted again stores and renders nothing."""

from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, delete, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, locked_subject
from applai.form.cv_headline import held
from applai.form.filling import FillingError, write_cv
from applai.models import Application, CvChange, Label, Offer
from applai.orchestrator import ApplicationState
from applai.profile import Profile, ProfileError, load_profile
from applai.text import word_diff
from applai.texts import correct
from applai.texts.cv import CvError, contract_intro, source_dump
from applai.texts.cv_tailoring import AGENT as CV_TAILORING
from applai.texts.cv_tailoring import INTRO_OVER_ONE_PAGE, INTRO_PATH, chosen_source
from applai.texts.drafting import AnswerStatus


class IntroRequest(BaseModel):
    """The candidate's own intro for the CV."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=20000)  # as an answer's edit (applai.texts.correct)


@dataclass(frozen=True)
class Edit:
    """The candidate's new intro for the CV of their application."""

    user_id: int
    application_id: int
    text: str


def _change(session: Session, application_id: int) -> CvChange | None:
    query = select(CvChange).where(CvChange.application_id == application_id)
    return session.scalar(query.where(CvChange.op == "intro"))


def _held_text(change: CvChange, warning: str | None) -> str:
    """The intro the CV holds with the change: the candidate's, else the tailored one, else the
    contract's (rejected, or dropped by the last render: over one page)."""
    if warning == INTRO_OVER_ONE_PAGE or change.status == AnswerStatus.REJECTED:
        return change.old_text
    if change.status == AnswerStatus.EDITED and change.edited_text:
        return change.edited_text
    return change.new_text or change.old_text


def _contract_intro(data_dir: Path, profile: Profile, offer: Offer, language: str | None) -> str:
    """The contract's intro in the CV source for the offer. Raises CvError."""
    text = (offer.title, offer.description, offer.contract)
    _, source, contract = chosen_source(data_dir, profile, *text, language)
    return contract_intro(source_dump(data_dir, source), contract)


def shown(session: Session, data_dir: Path, application: Application, offer: Offer) -> str | None:
    """The CV's intro: the candidate's, else the tailored one, else the contract's; none with no
    CV source to read. Raises ProfileError."""
    profile = load_profile(data_dir)
    if not profile.cv_sources:
        return None
    if (change := _change(session, application.id)) is not None:
        return _held_text(change, application.cv_warning)
    try:
        return _contract_intro(data_dir, profile, offer, application.copilot_language)
    except CvError:
        return None


def _editable(
    session: Session, runner: AgentRunner | None, profile: Profile, asked: Edit
) -> Application:
    """The application whose intro the candidate edits. Raises NotFound and GateRefused."""
    aid = asked.application_id
    app = correct.cv_draft(session, asked.user_id, aid, copilot=True)
    if app.copilot_at is None:
        raise correct.GateRefused(f"Application {aid} was not taken by copilot.")
    if not profile.cv_sources:
        raise correct.GateRefused(f"Application {aid}'s CV has no source.")
    if not asked.text.strip():
        raise correct.GateRefused("The intro is empty.")
    tailoring = runner and runner.held(CV_TAILORING, locked_subject(application_id=aid))
    if app.state != ApplicationState.DRAFTED and tailoring:
        raise correct.GateRefused(f"Application {aid}'s CV is being tailored.")
    return app


def edit(
    runner: AgentRunner | None, database: Engine, data_dir: Path, profile: Profile, asked: Edit
) -> None:
    """Store the candidate's intro and, past drafted, render cv.pdf again. Raises NotFound, and
    GateRefused when the application is not copilot's or is over, its CV has no source, the
    intro is empty or takes the CV over one page, a run holds it, or the render fails."""
    aid, text = asked.application_id, asked.text.strip()
    with held(runner, aid):
        with Session(database) as session, session.begin():
            app = _editable(session, runner, profile, asked)
            drafted = app.state == ApplicationState.DRAFTED
            offer, change = session.get_one(Offer, app.offer_id), _change(session, aid)
            mine = change is not None and change.status == AnswerStatus.EDITED
            if mine and change and _held_text(change, app.cv_warning) == text:
                return  # the CV holds it already: nothing to store nor render
            was = (change.status, change.edited_text) if change else None
            undo = Undo(app.cv_photo, app.cv_warning, was)
            if change is None:
                change = _made(session, data_dir, profile, app, offer)
            before = _held_text(change, app.cv_warning)
            change.status, change.edited_text = AnswerStatus.EDITED, text
            if app.cv_photo is None:  # untailored: a tailoring of this intro alone, no photo
                app.cv_photo, app.cv_warning = "without", None
            label = correct.cv_label(app, AnswerStatus.EDITED, True, diff=word_diff(before, text))
            session.add(label)
            session.flush()
            ids, rendered = (change.id, label.id), (offer.title, offer.description, offer.contract)
            language = app.copilot_language
        if drafted:  # the plan renders it
            return
        try:
            write_cv(database, data_dir, aid, profile, rendered, language, strict=True)
        except Exception as error:
            _put_back(database, aid, ids, undo)
            if isinstance(error, CvError) and str(error) == INTRO_OVER_ONE_PAGE:
                raise correct.GateRefused("The intro takes the CV over one page.") from None
            if not isinstance(error, CvError | FillingError | ProfileError):
                raise
            raise correct.GateRefused(f"The CV could not be rendered: {error}") from None


@dataclass(frozen=True)
class Undo:
    """What an edit changed: the CV's photo and warning, and the intro change's status and
    edited text, none when the edit made it."""

    photo: str | None
    warning: str | None
    change: tuple[str, str | None] | None


def _made(
    session: Session, data_dir: Path, profile: Profile, app: Application, offer: Offer
) -> CvChange:
    """A new intro change, from the contract's intro. Raises GateRefused."""
    try:
        contract = _contract_intro(data_dir, profile, offer, app.copilot_language)
    except CvError as error:
        raise correct.GateRefused(f"The CV source could not be read: {error}") from None
    where = {"user_id": app.user_id, "application_id": app.id, "op": "intro", "path": INTRO_PATH}
    change = CvChange(**where, old_text=contract, new_text=contract, facts=[])
    session.add(change)
    return change


def _put_back(database: Engine, aid: int, ids: tuple[int, int], undo: Undo) -> None:
    """The intro change, the CV's photo and warning as before the edit, its label dropped."""
    change_id, label_id = ids
    with Session(database) as session, session.begin():
        app = session.get_one(Application, aid)
        app.cv_photo, app.cv_warning = undo.photo, undo.warning
        session.execute(delete(Label).where(Label.id == label_id))
        if undo.change is None:
            session.execute(delete(CvChange).where(CvChange.id == change_id))
        else:
            change = session.get_one(CvChange, change_id)
            change.status, change.edited_text = undo.change
