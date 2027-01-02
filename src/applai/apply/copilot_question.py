"""A question the candidate points at on copilot (#1234): a box the extension read under a poor
label (labelOf falls back to its name, « question_12345 »), given the question's words, has its
answer drafted for it.

ask() takes the box's index among the fields of the page code fills, as code fill's actions name
it (applai.apply.code_fill), on a copilot application whose form code read, neither sent nor
dropped, and not while its fill is planned (refill would refuse the text): else Refused; a box
that is no text or textarea of that page, BadField. The question is stored on the field as
`question`, beside its label, which stays the page's: the fill's actions and reports match on it;
Drafting reads it wherever it reads the field's question (applai.texts.draft.base.question_of).

Its answer is drafted as applai.apply.by_hand.generate drafts one item, under Drafting's lock
(AlreadyRunning while Drafting runs), then judged, and replaces the answer the field had, pending;
past drafted it is accepted and handed to the page by refill (applai.apply.code_refill.refill). An
instruction, if any, is sent with the question to that run alone. A failure (a failed run, no fact
that answers it, a text the page cannot take) is kept as draft_error, and the field keeps its
question and its answer. The field and the answer are written under the database's write lock,
from the application read again: what another writer kept meanwhile (a report, a page) stays.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.apply.by_hand import take_draft
from applai.apply.code_refill import EARLY, refill
from applai.database import hold_write_lock
from applai.form.fill_queue import page_keys
from applai.models import LOCAL_USER_ID, Application, DraftAnswer, Offer
from applai.orchestrator import ApplicationState
from applai.profile import Profile
from applai.texts import drafting
from applai.texts.adjust import kept_error
from applai.texts.draft.agent import AGENT as DRAFTING
from applai.texts.draft.agent import prompt_edits, prompt_writing_rules
from applai.texts.draft.checks import DraftingError
from applai.texts.draft.judge import judge_answers
from applai.texts.draft.refusal import Refusal
from applai.texts.gate.decision import NotFound


class Question(BaseModel):
    """The box pointed at, by its index in the page's read, the question's words, and what the
    candidate asks of its answer, if anything."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    field: int = Field(ge=0)
    label: str = Field(min_length=1, max_length=2000)
    instruction: str | None = Field(None, max_length=2000)


class Refused(Refusal):
    """The application takes no question now: why."""


class BadField(Refusal):
    """The box is no text or textarea of the page code fills: why."""


def ask(
    runner: AgentRunner, database: Engine, application_id: int, question: Question, profile: Profile
) -> None:
    """Draft the answer to the question for its box, and store both (this module's docstring).
    Raises NotFound, Refused, BadField and AlreadyRunning before any run; AgentError and
    DraftingError after it, kept as draft_error. No session is held open while the agents run."""
    with runner.lock(DRAFTING, application_id=application_id):
        with Session(database) as session:
            application = session.get(Application, application_id)
            if application is None or application.user_id != LOCAL_USER_ID:
                raise NotFound(application_id)
            read = _box(application, question.field)
            o = session.get_one(Offer, application.offer_id)
            sent = {"title": o.title, "company": o.company, "description": o.description}
            fields = list(application.form_fields or [])
            rules = prompt_writing_rules(session, LOCAL_USER_ID)
            edits = prompt_edits(session, LOCAL_USER_ID)
            language, ids = application.copilot_language, (o.id, application_id)
        words = {"question": question.label, "instruction": question.instruction}
        fields[read] = fields[read] | {k: v for k, v in words.items() if v}  # this run's
        asked = (sent, fields, profile, ([read], None), rules, edits, language)
        try:
            [row] = drafting.draft_items(runner, database, *ids, *asked)
            if row.missing is not None:
                why = f"Drafting found no fact to answer field {question.field}."
                raise DraftingError(why, "refused_no_fact")
            judge_answers(runner, database, *ids, [row], profile, fields, o.company)
            _store(database, application_id, (read, len(fields)), question.label, row)
        except Exception as error:  # these messages hold no candidate data
            known = isinstance(error, AgentError | DraftingError)
            _record(database, application_id, str(error) if known else type(error).__name__)
            raise


def _box(application: Application, n: int) -> int:
    """The box's index in the form's read, n its index among the fields of the page code fills.
    Raises Refused and BadField."""
    aid, state = application.id, application.state
    copilot = application.copilot_at is not None and application.by_hand_at is None
    if not copilot or not application.code_read:
        why = f"Application {aid}'s form was not read by code on copilot: write it there."
        raise Refused(why, "refused_unread_box")
    if not drafting.drafts_open(application, copilot=True):
        raise Refused(
            f"Application {aid} is {state}: its texts are closed.", "refused_texts_closed"
        )
    planning = application.fill_plan is None and application.fill_error is None
    if state == ApplicationState.ANSWERS_CHECKED and planning:
        raise Refused(f"Application {aid}'s fill is being planned: ask after.", "refused_planning")
    fields = application.fields_to_fill
    on = list(page_keys(fields))
    read = application.read_at.get(on[n]) if n < len(on) else None
    if read is None or fields[on[n]]["type"] not in ("text", "textarea"):
        raise BadField(f"Field {n} is no text box applAI read in the page.", "refused_unread_box")
    return read


def _store(
    database: Engine, application_id: int, box: tuple[int, int], words: str, row: DraftAnswer
) -> None:
    """Replace the box's answer with row and give its field the question, from the application
    read again under the database's write lock (refill takes it past drafted). box: the box's
    index and the number of fields read when the run began: a page joined since (its Drafting
    met this run's lock and was dropped) moves the application, so the run fails and is retried."""
    read, seen = box
    with Session(database) as session, session.begin():
        application = session.get_one(Application, application_id)
        early = application.state in EARLY
        if early:
            hold_write_lock(session)
            session.refresh(application)
        query = select(DraftAnswer).where(
            DraftAnswer.application_id == application_id, DraftAnswer.field_index == read
        )
        answer = session.scalar(query) or DraftAnswer(
            user_id=LOCAL_USER_ID, application_id=application_id, field_index=read
        )
        before = answer.edited_text or answer.text
        take_draft(answer, row)
        session.add(answer)
        refill(session, application, answer, before)  # past drafted: accepted, the page gets it
        moved = (application.state in EARLY) != early or not application.code_read
        moved = moved or len(application.form_fields or []) != seen
        closed = not drafting.drafts_open(application, copilot=True)
        if moved or closed:
            why = f"Application {application_id} moved while it was drafted."
            raise DraftingError(why, "refused_texts_closed" if closed else None)
        at = {r: i for i, r in application.read_at.items()}.get(read)
        application.form_fields = _asked(application.form_fields or [], read, words)
        if application.fill_fields is not None and at is not None:
            application.fill_fields = _asked(application.fill_fields, at, words)
        application.draft_error = kept_error(application)


def _asked(fields: list[dict[str, Any]], index: int, words: str) -> list[dict[str, Any]]:
    return [field | {"question": words} if i == index else field for i, field in enumerate(fields)]


def _record(database: Engine, application_id: int, error: str) -> None:
    """Keep error as the application's draft_error while its texts are open."""
    with Session(database) as session, session.begin():
        application = session.get_one(Application, application_id)
        if drafting.drafts_open(application, copilot=True):
            application.draft_error = error
