"""A rewrite: texts drafted again from the candidate's remarks on passages, or from an instruction.

Each remark is a correction label at the answers level (ADR 0004), and a kept one becomes a
writing rule (applai.texts.gate.writing_rules) before Drafting runs. A text that fails keeps its
previous version and the rewrite is posted again to finish (applai.texts.adjust does the drafting
of each text). Functions write in the caller's session and do not commit.
"""

from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.database import hold_write_lock
from applai.models import Application, DraftAnswer, Label, WritingRule
from applai.profile import Profile
from applai.texts.adjust import Asked, Refill, kept_error, passage_problem, redraft, rewrite_key
from applai.texts.correct import ANSWERS_LEVEL, Draft, draft, gate_answers, refuse_earlier
from applai.texts.draft.agent import AGENT as DRAFTING
from applai.texts.draft.answer import AnswerStatus
from applai.texts.draft.checks import DraftingError
from applai.texts.draft.refusal import Refusal
from applai.texts.drafting import drafts_open
from applai.texts.gate.decision import GateRefused, NotFound, owned_application

REMARK_DECISION = "remark"


class InvalidPassage(Refusal):
    """A remark's passage does not appear in the answer's text."""


class Remark(BaseModel):
    """One remark on a passage of a drafted answer or cover letter."""

    model_config = ConfigDict(extra="forbid")

    answer_id: int
    passage: str = Field(min_length=1, max_length=20000)
    text: str = Field(min_length=1, max_length=2000)
    keep: bool = True
    only_passage: bool = False  # the passage alone is written again (applai.texts.adjust)

    @model_validator(mode="after")
    def _not_blank(self) -> "Remark":
        if not self.passage.strip():
            raise ValueError("a remark needs a non-empty passage")
        self.text = self.text.strip()
        if not self.text:
            raise ValueError("a remark needs what is wrong")
        return self


class RewriteRequest(BaseModel):
    """Remarks on passages and/or one instruction to draft texts again."""

    model_config = ConfigDict(extra="forbid")

    remarks: list[Remark] = Field(default_factory=list[Remark], max_length=100)
    instruction: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _not_empty(self) -> "RewriteRequest":
        self.instruction = self.instruction.strip() or None if self.instruction else None
        if not self.remarks and not self.instruction:
            raise ValueError("give at least one remark or an instruction")
        passages = {r.answer_id for r in self.remarks if r.only_passage}
        if passages & {r.answer_id for r in self.remarks if not r.only_passage}:
            raise ValueError("an answer's remarks are all only_passage or none")
        return self


def _set_draft_error(
    database: Engine, application_id: int, error: str, key: str, done: set[int],
    rules_saved: bool = False,
) -> None:  # fmt: skip
    with Session(database) as session, session.begin():
        application = session.get_one(Application, application_id)
        if drafts_open(application, copilot=True):
            application.draft_error = error
            state = {"key": key, "done": sorted(done), "rules_saved": rules_saved}
            application.rewrite_state = state if done or rules_saved else None


def answer_label(
    app: Application, answer_id: int, before: str, decision: str, note: str | None, **more: Any
) -> Label:
    return Label(user_id=app.user_id, offer_id=app.offer_id, application_id=app.id,
                 level=ANSWERS_LEVEL, decision=decision, reasons=[], note=note, correction=True,
                 answer_id=answer_id, rejected_text=before, **more)  # fmt: skip


def rewrite(
    runner: AgentRunner,
    database: Engine,
    user_id: int,
    application_id: int,
    request: RewriteRequest,
    profile: Profile,
    refill: Refill,
) -> Draft:
    """Draft again each text with a remark (or every text given only an instruction, but an
    answer copied from a base answer: no model writes it unasked).

    Refuses with InvalidPassage (422) before drafting anything if a passage is missing from
    its text or overlaps another (applai.texts.adjust). Kept remarks become writing rules
    before Drafting runs: a failed run keeps them, and posting the same rewrite again adds no
    rule. Each remark is a correction label at the answers level once its text succeeds; on
    failure, that text keeps its previous version, draft_error shows, and posting the same
    rewrite again skips texts already rewritten. A remark with only_passage has its passage
    alone drafted again; refill gives the page each new text as it is stored, made ready before."""
    with runner.lock(DRAFTING, application_id=application_id):
        key = rewrite_key(request)
        with Session(database) as session, session.begin():
            hold_write_lock(session)  # a tab posted now (copilot_tab) is read, or sees this run
            application = owned_application(session, user_id, application_id)
            if not drafts_open(application, copilot=True):  # drafted, by hand, or copilot
                why = f"Application {application_id} is {application.state}, not drafted."
                raise GateRefused(why, "refused_texts_closed")
            current = gate_answers(session, application)
            by_id = {answer.id: answer for answer in current}
            state = application.rewrite_state
            same = bool(state and state.get("key") == key)
            done: set[int] = set(state["done"]) if same and state else set()
            rules_saved = bool(state.get("rules_saved")) if same and state else False
            by_answer: dict[int, list[Remark]] = {}
            for remark in request.remarks:
                answer = session.get(DraftAnswer, remark.answer_id)
                if answer is None or answer.application_id != application.id:
                    raise NotFound(remark.answer_id)
                refuse_earlier(session, application, answer)
                by_answer.setdefault(remark.answer_id, []).append(remark)
            targets = [a.id for a in current if a.id in by_answer
                       or (not by_answer and a.base_answer is None)]  # fmt: skip
            remaining = [aid for aid in targets if aid not in done]
            for aid in remaining:
                shown = by_id[aid].edited_text or by_id[aid].text
                if problem := passage_problem(shown, by_answer.get(aid, [])):
                    # a passage gone: the text was edited since the panel read it
                    code = "refused_changed" if problem == "Passage not found" else None
                    raise InvalidPassage(f"{problem} in answer {aid}.", code)
            kept = [r for r in request.remarks if r.keep]
            if kept and not rules_saved:
                session.add_all(
                    WritingRule(user_id=user_id, application_id=application.id,
                                passage=r.passage, text=r.text) for r in kept
                )  # fmt: skip
                rules_saved = True
                application.rewrite_state = {"key": key, "done": sorted(done), "rules_saved": True}
        errors: list[AgentError | DraftingError] = []
        for aid in remaining:
            items = by_answer.get(aid, [])
            said = [{"passage": r.passage, "text": r.text} for r in items]
            alone = any(r.only_passage for r in items)
            asked = Asked(aid, said, request.instruction, alone, refill.ready)

            def _record(
                session: Session, app: Application, answer: DraftAnswer, before: str,
                *, remarks: list[Remark] = items,
            ) -> None:  # fmt: skip
                refill(session, app, answer, before)  # first: it may take the database's write lock
                labels = (
                    [answer_label(app, answer.id, before, REMARK_DECISION, r.text,
                                  passage=r.passage, keep=r.keep) for r in remarks]
                    if remarks
                    else [answer_label(app, answer.id, before, AnswerStatus.REJECTED,
                                       request.instruction)]
                )  # fmt: skip
                session.add_all(labels)
                app.rewrite_state = {
                    "key": key, "done": sorted(done | {answer.id}), "rules_saved": rules_saved,
                }  # fmt: skip

            try:
                redraft(runner, database, asked, profile, _record)
                done.add(aid)
            except (AgentError, DraftingError) as error:
                errors.append(error)
            except Exception as error:
                _set_draft_error(
                    database, application_id, type(error).__name__, key, done, rules_saved
                )
                raise
        if errors:
            message = "; ".join(map(str, errors))
            _set_draft_error(database, application_id, message, key, done, rules_saved)
            codes = {e.code if isinstance(e, DraftingError) else None for e in errors}
            code = codes.pop() if len(codes) == 1 else None  # one reason for all, else none
            with Session(database) as session:  # closed meanwhile: that is the reason
                if not drafts_open(session.get_one(Application, application_id), copilot=True):
                    code = "refused_texts_closed"
            raise DraftingError(message, code)
        with Session(database) as session, session.begin():
            application = session.get_one(Application, application_id)
            if drafts_open(application, copilot=True):
                application.draft_error, application.rewrite_state = kept_error(application), None
            return draft(session, user_id, application_id, profile)
