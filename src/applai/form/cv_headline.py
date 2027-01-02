"""The CV's title line in the extension's side panel, on copilot (#1095): shown, kept or edited.

title_line is what the panel shows: the tailored headline, else the CV source's line for the offer
(source_line, which Review reads too, applai.form.review.problems.attachments). edit() replaces the
headline as the Correct screen does (applai.texts.gate.cv.edit_cv_headline), its rules and its
label, then, past drafted, renders cv.pdf again with it (applai.form.filling.write_cv). Both edit()
and keep() hold Drafting's lock on the application: two edits never overlap. Past drafted, an edit
is refused while copilot's CV tailoring runs (applai.pipeline.cv_tailoring stores its own headline);
drafted, the one « Rouvrir » runs keeps it (applai.texts.cv_tailoring_again). A render that fails
puts the headline back and drops its label, the old cv.pdf kept: the same edit posted again renders
once. keep() records « Garder » as one accepted label, once; nothing else changes.

The CV's intro (#1236) the same way: edit_intro() stores the candidate's as the intro change's
edited_text, its status edited; with no intro change, one is made, its old_text (and new_text:
nothing was drafted) the contract's intro. It cites no fact, as an answer the candidate edits: the
judge does not read it, only the one-page rule holds. One correction label keeps its diff against
the intro the CV held. cv.pdf is rendered strictly (applai.texts.cv_tailoring.tailored_pdf),
drafted too: a CV it takes over one page, or a failed render, puts it back. The edit holds CV
tailoring's lock too: refused while a tailoring runs, none starts till it ends. A tailoring run
again keeps it (applai.texts.cv_tailoring.store). The same intro posted again changes nothing.
shown_intro is what the panel shows."""

from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, AlreadyRunning, locked_subject
from applai.form.filling import FillingError, write_cv
from applai.models import Application, CvChange, Label, Offer
from applai.orchestrator import ApplicationState
from applai.profile import Profile, ProfileError, load_profile
from applai.text import word_diff
from applai.texts.cv import HEADLINE_SUFFIXES
from applai.texts.cv_tailoring import AGENT as CV_TAILORING
from applai.texts.cv_tailoring import INTRO_OVER_ONE_PAGE, chosen_source
from applai.texts.draft.agent import AGENT as DRAFTING
from applai.texts.draft.answer import AnswerStatus
from applai.texts.draft.cv_checks import INTRO_PATH
from applai.texts.gate.cv import (
    CV_LEVEL,
    HeadlineRequest,
    cv_draft,
    cv_label,
    edit_cv_headline,
)
from applai.texts.gate.decision import GateRefused
from applai.texts.pdf.cv_source import CvError, contract_intro, source_dump

KEPT = "headline kept"  # the note of « Garder »'s label: a CV change's accepted label has none

type OfferText = tuple[str, str | None, str | None]  # its title, description and contract


@dataclass(frozen=True)
class Edit[T]:
    """The candidate's new headline, or intro text, for the CV of their application."""

    user_id: int
    application_id: int
    request: T


def source_line(
    data_dir: Path,
    profile: Profile,
    offer: OfferText,
    language: str | None,
    checked_contract: str | None,
) -> tuple[str, str] | None:
    """The CV source's title line for the offer (applai.texts.cv_tailoring.chosen_source), and the
    suffix a tailored headline takes; none for a fixed CV, with no cv_sources. Raises CvError."""
    if not profile.cv_sources:
        return None
    lang, source, chosen = chosen_source(data_dir, profile, *offer, language, checked_contract)
    line = source_dump(data_dir, source)["headlines"][chosen]
    return line, HEADLINE_SUFFIXES.get((chosen, lang), "")


def title_line(data_dir: Path, application: Application, offer: Offer) -> str | None:
    """The CV's headline, else its source's title line; none with no source to read. Raises
    ProfileError."""
    if application.cv_headline is not None:
        return application.cv_headline
    text = (offer.title, offer.description, offer.contract)
    language, kept = application.copilot_language, application.cv_contract
    try:
        line = source_line(data_dir, load_profile(data_dir), text, language, kept)
    except CvError:
        return None
    return line[0] if line else None


@contextmanager
def _held(
    runner: AgentRunner | None, application_id: int, agent: str = DRAFTING
) -> Generator[None]:
    """The agent's lock on the application, Drafting's by default."""
    try:
        lock = runner.lock(agent, application_id=application_id) if runner else nullcontext()
    except AlreadyRunning:
        what = " is being drafted" if agent == DRAFTING else "'s CV is being tailored"
        why = f"Application {application_id}{what}."
        raise GateRefused(why, "refused_drafting") from None
    with lock:
        yield


def edit(
    runner: AgentRunner | None,
    database: Engine,
    data_dir: Path,
    profile: Profile,
    asked: Edit[HeadlineRequest],
) -> None:
    """Replace the headline and, past drafted, render cv.pdf again. Raises NotFound, and
    GateRefused when a rule refuses it, a run holds the application, or the render fails."""
    aid = asked.application_id
    with _held(runner, aid):
        with Session(database) as session, session.begin():
            app = cv_draft(session, asked.user_id, aid, copilot=True)
            before = app.cv_headline, app.cv_photo, app.cv_warning
            edit_cv_headline(session, asked.user_id, aid, asked.request, data_dir, profile)
            label = session.scalar(select(func.max(Label.id)).where(Label.application_id == aid))
            offer = session.get_one(Offer, app.offer_id)
            text: OfferText = (offer.title, offer.description, offer.contract)
            language, drafted = app.copilot_language, app.state == ApplicationState.DRAFTED
            if (
                not drafted
                and runner
                and runner.held(CV_TAILORING, locked_subject(application_id=aid))
            ):
                raise GateRefused(f"Application {aid}'s CV is being tailored.", "refused_drafting")
        if drafted or profile.cv_sources is None:  # the plan renders it, or a fixed CV
            return
        try:
            write_cv(database, data_dir, aid, profile, text, language)
        except Exception as error:
            with Session(database) as session, session.begin():
                app = session.get_one(Application, aid)
                app.cv_headline, app.cv_photo, app.cv_warning = before
                session.execute(delete(Label).where(Label.id == label))
            if not isinstance(error, CvError | FillingError | ProfileError):
                raise
            raise GateRefused(f"The CV could not be rendered: {error}") from None


def keep(runner: AgentRunner | None, database: Engine, user_id: int, application_id: int) -> None:
    """Record « Garder » as one accepted CV label, once."""
    with _held(runner, application_id), Session(database) as session, session.begin():
        application = cv_draft(session, user_id, application_id, copilot=True)
        kept = select(Label.id).where(
            Label.application_id == application_id,
            Label.level == CV_LEVEL,
            Label.decision == AnswerStatus.ACCEPTED,
            Label.note == KEPT,
        )
        if session.scalar(kept) is None:
            session.add(cv_label(application, AnswerStatus.ACCEPTED, False, note=KEPT))


class IntroRequest(BaseModel):
    """The candidate's own intro for the CV."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=20000)  # as an answer's edit (applai.texts.gate.decision)


def _intro_change(session: Session, application_id: int) -> CvChange | None:
    query = select(CvChange).where(CvChange.application_id == application_id)
    return session.scalar(query.where(CvChange.op == "intro"))


def _held_intro(change: CvChange, warning: str | None) -> str:
    """The intro the CV holds with the change: the candidate's, else the tailored one, else the
    contract's (rejected, or dropped by the last render: over one page)."""
    if INTRO_OVER_ONE_PAGE in (warning or "") or change.status == AnswerStatus.REJECTED:
        return change.old_text
    if change.status == AnswerStatus.EDITED and change.edited_text:
        return change.edited_text
    return change.new_text or change.old_text


def _contract_intro(data_dir: Path, profile: Profile, offer: Offer, app: Application) -> str:
    """The contract's intro in the CV source for the offer. Raises CvError."""
    text = (offer.title, offer.description, offer.contract)
    chosen = chosen_source(data_dir, profile, *text, app.copilot_language, app.cv_contract)
    _, source, contract = chosen
    return contract_intro(source_dump(data_dir, source), contract)


def shown_intro(
    session: Session, data_dir: Path, application: Application, offer: Offer
) -> str | None:
    """The CV's intro: the candidate's, else the tailored one, else the contract's; none with no
    CV source to read. Raises ProfileError."""
    profile = load_profile(data_dir)
    if not profile.cv_sources:
        return None
    if (change := _intro_change(session, application.id)) is not None:
        return _held_intro(change, application.cv_warning)
    try:
        return _contract_intro(data_dir, profile, offer, application)
    except CvError:
        return None


def _intro_editable(session: Session, profile: Profile, asked: Edit[str]) -> Application:
    """The application whose intro the candidate edits. Raises NotFound and GateRefused."""
    aid = asked.application_id
    app = cv_draft(session, asked.user_id, aid, copilot=True)
    if app.copilot_at is None:
        raise GateRefused(f"Application {aid} was not taken by copilot.")
    if not profile.cv_sources:
        raise GateRefused(f"Application {aid}'s CV has no source.")
    if not asked.request.strip():
        raise GateRefused("The intro is empty.", "refused_intro_empty")
    return app


def edit_intro(
    runner: AgentRunner | None, database: Engine, data_dir: Path, profile: Profile, asked: Edit[str]
) -> None:
    """Store the candidate's intro and render cv.pdf again, under Drafting's and CV tailoring's
    locks: no tailoring stores during the render. Raises NotFound, and GateRefused when the
    application is not copilot's or is over, its CV has no source, the intro is empty or takes
    the CV over one page, a run holds it, or the render fails."""
    aid, text = asked.application_id, asked.request.strip()
    with _held(runner, aid), _held(runner, aid, CV_TAILORING):
        with Session(database) as session, session.begin():
            app = _intro_editable(session, profile, asked)
            offer, change = session.get_one(Offer, app.offer_id), _intro_change(session, aid)
            mine = change is not None and change.status == AnswerStatus.EDITED
            if mine and change and _held_intro(change, app.cv_warning) == text:
                return  # the CV holds it already: nothing to store nor render
            was = (change.status, change.edited_text) if change else None
            undo = _Undo(app.cv_photo, app.cv_warning, was)
            if change is None:
                change = _made_intro(data_dir, profile, app, offer)
                session.add(change)
            before = _held_intro(change, app.cv_warning)
            change.status, change.edited_text = AnswerStatus.EDITED, text
            if app.cv_photo is None:  # untailored: a tailoring of this intro alone, no photo
                app.cv_photo, app.cv_warning = "without", None
            label = cv_label(app, AnswerStatus.EDITED, True, diff=word_diff(before, text))
            session.add(label)
            session.flush()
            ids, rendered = (change.id, label.id), (offer.title, offer.description, offer.contract)
            language = app.copilot_language
        try:
            write_cv(database, data_dir, aid, profile, rendered, language, strict=True)
        except Exception as error:
            _put_back(database, aid, ids, undo)
            if isinstance(error, CvError) and str(error) == INTRO_OVER_ONE_PAGE:
                why = "The intro takes the CV over one page."
                raise GateRefused(why, "refused_intro_long") from None
            if not isinstance(error, CvError | FillingError | ProfileError):
                raise
            raise GateRefused(f"The CV could not be rendered: {error}") from None


@dataclass(frozen=True)
class _Undo:
    """What an intro's edit changed: the CV's photo and warning, and the intro change's status
    and edited text, none when the edit made it."""

    photo: str | None
    warning: str | None
    change: tuple[str, str | None] | None


def _made_intro(data_dir: Path, profile: Profile, app: Application, offer: Offer) -> CvChange:
    """A new intro change, from the contract's intro. Raises GateRefused."""
    try:
        contract = _contract_intro(data_dir, profile, offer, app)
    except CvError as error:
        raise GateRefused(f"The CV source could not be read: {error}") from None
    where = {"user_id": app.user_id, "application_id": app.id, "op": "intro", "path": INTRO_PATH}
    return CvChange(**where, old_text=contract, new_text=contract, facts=[])


def _put_back(database: Engine, aid: int, ids: tuple[int, int], undo: _Undo) -> None:
    """The intro change, the CV's photo and warning as before the edit, its label dropped."""
    change_id, label_id = ids
    with Session(database) as session, session.begin():
        app = session.get_one(Application, aid)
        app.cv_photo, app.cv_warning = undo.photo, undo.warning
        session.execute(delete(Label).where(Label.id == label_id))
        if undo.change is None:
            session.execute(delete(CvChange).where(CvChange.id == change_id))
        elif (change := session.get(CvChange, change_id)) is not None:  # not replaced meanwhile
            change.status, change.edited_text = undo.change
