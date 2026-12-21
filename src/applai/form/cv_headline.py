"""The CV's title line in the extension's side panel, on copilot (#1095): shown, kept or edited.

title_line is what the panel shows: the tailored headline, else the CV source's line for the offer
(source_line, which Review reads too, applai.form.review.problems.attachments). edit() replaces the
headline as the Correct screen does (applai.texts.gate.cv.edit_cv_headline), its rules and its
label, then, past drafted, renders cv.pdf again with it (applai.form.filling.write_cv). Both edit()
and keep() hold Drafting's lock on the application: two edits never overlap. Past drafted, an edit
is refused while copilot's CV tailoring runs (applai.pipeline.cv_tailoring stores its own headline);
drafted, the one « Rouvrir » runs keeps it (applai.texts.cv_tailoring_again). A render that fails
puts the headline back and drops its label, the old cv.pdf kept: the same edit posted again renders
once. keep() records « Garder » as one accepted label, once; nothing else changes."""

from collections.abc import Generator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, delete, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, AlreadyRunning, locked_subject
from applai.form.filling import FillingError, write_cv
from applai.models import Application, Label, Offer
from applai.orchestrator import ApplicationState
from applai.profile import Profile, ProfileError, load_profile
from applai.texts.cv import HEADLINE_SUFFIXES
from applai.texts.cv_tailoring import AGENT as CV_TAILORING
from applai.texts.cv_tailoring import chosen_source
from applai.texts.drafting import AGENT as DRAFTING
from applai.texts.drafting import AnswerStatus
from applai.texts.gate.cv import (
    CV_LEVEL,
    HeadlineRequest,
    cv_draft,
    cv_label,
    edit_cv_headline,
)
from applai.texts.gate.decision import GateRefused
from applai.texts.pdf.cv_source import CvError, source_dump

KEPT = "headline kept"  # the note of « Garder »'s label: a CV change's accepted label has none

type OfferText = tuple[str, str | None, str | None]  # its title, description and contract


@dataclass(frozen=True)
class Edit:
    """The candidate's new headline for the CV of their application."""

    user_id: int
    application_id: int
    request: HeadlineRequest


def source_line(
    data_dir: Path, profile: Profile, offer: OfferText, language: str | None
) -> tuple[str, str] | None:
    """The CV source's title line for the offer (applai.texts.cv_tailoring.chosen_source), and the
    suffix a tailored headline takes; none for a fixed CV, with no cv_sources. Raises CvError."""
    if not profile.cv_sources:
        return None
    lang, source, chosen = chosen_source(data_dir, profile, *offer, language)
    line = source_dump(data_dir, source)["headlines"][chosen]
    return line, HEADLINE_SUFFIXES.get((chosen, lang), "")


def title_line(data_dir: Path, application: Application, offer: Offer) -> str | None:
    """The CV's headline, else its source's title line; none with no source to read. Raises
    ProfileError."""
    if application.cv_headline is not None:
        return application.cv_headline
    text = (offer.title, offer.description, offer.contract)
    try:
        line = source_line(data_dir, load_profile(data_dir), text, application.copilot_language)
    except CvError:
        return None
    return line[0] if line else None


@contextmanager
def _held(runner: AgentRunner | None, application_id: int) -> Generator[None]:
    """Drafting's lock on the application."""
    try:
        lock = runner.lock(DRAFTING, application_id=application_id) if runner else nullcontext()
    except AlreadyRunning:
        raise GateRefused(f"Application {application_id} is being drafted.") from None
    with lock:
        yield


def edit(
    runner: AgentRunner | None, database: Engine, data_dir: Path, profile: Profile, asked: Edit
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
                raise GateRefused(f"Application {aid}'s CV is being tailored.")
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
