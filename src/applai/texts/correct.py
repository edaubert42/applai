"""The answers gate (« Correct »): the drafted answers the candidate reads, and their labels.

Each decision on an answer is a label at the answers level (ADR 0004): accepting is not a
correction; editing and rejecting are. An edit keeps the candidate's text and its word diff
against the drafted text; a rejected answer is drafted again alone (applai.texts.drafting). Once
every answer is accepted or edited, or cleared while its field is optional (by Drafting when
no fact answers it, or by the candidate: « Laisser vide »), and every
change of CV tailoring (applai.texts.cv_tailoring) is decided the same way, as a label at the "cv"
level, the candidate moves the application to answers_checked. A later page that asks open
questions has its own gate (applai.texts.drafting.gate_page): it reads that page's answers only,
and refuses decisions on earlier answers and on the CV, whose labels stay. Functions write
in the caller's session and do not commit.
"""

import json
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, model_validator
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.models import Application, CvChange, DraftAnswer, Label, Offer, WritingRule
from applai.orchestrator import Actor, ApplicationState, move
from applai.profile import Profile
from applai.text import word_diff as word_diff  # applai.apply.copilot's from here
from applai.texts.adjust import Asked, Refill, kept_error, overlap, redraft, rewrite_key
from applai.texts.cv import offer_language
from applai.texts.cv_tailoring import headline_problem, title_line_problem
from applai.texts.drafting import (
    AGENT as DRAFTING,
)
from applai.texts.drafting import (
    COVER_LETTER,
    AnswerStatus,
    DraftingError,
    drafts_open,
    gate_page,
    letter_closing,
    optional,
    sentence_text,
)

ANSWERS_LEVEL = "answers"
CV_LEVEL = "cv"
NOT_JUDGED = "not_judged"
REMARK_DECISION = "remark"
_RESOLVED = (AnswerStatus.ACCEPTED, AnswerStatus.EDITED)


class AnswerDecision(StrEnum):
    ACCEPT = "accept"
    EDIT = "edit"
    REJECT = "reject"
    CLEAR = "clear"  # leave a missing answer on an optional field blank


_CORRECTIONS = (AnswerDecision.EDIT, AnswerDecision.REJECT)  # clearing agrees: nothing was drafted
_STATUS = {
    AnswerDecision.ACCEPT: AnswerStatus.ACCEPTED,
    AnswerDecision.EDIT: AnswerStatus.EDITED,
    AnswerDecision.REJECT: AnswerStatus.REJECTED,
    AnswerDecision.CLEAR: AnswerStatus.CLEARED,
}


class AnswerRequest(BaseModel):
    """A decision on an answer: an edit has its text, a reject its reason, a clear neither."""

    model_config = ConfigDict(extra="forbid")

    decision: AnswerDecision
    text: str | None = Field(default=None, max_length=20000)
    reason: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def _what_each_decision_needs(self) -> "AnswerRequest":
        edits = self.decision == AnswerDecision.EDIT
        if edits != bool(self.text and self.text.strip()):
            raise ValueError("an edit, and only an edit, has a text")
        if self.decision == AnswerDecision.REJECT and not (self.reason and self.reason.strip()):
            raise ValueError("reject needs a reason")
        return self


class CitedFact(BaseModel):
    id: str
    text: str | None  # none: no longer in the profile


class Sentence(BaseModel):
    text: str
    facts: list[CitedFact]


class Answer(BaseModel):
    id: int
    kind: str  # question or cover_letter
    field_index: int
    label: str
    sentences: list[Sentence]
    text: str  # as drafted
    edited_text: str | None
    status: AnswerStatus
    missing: str | None  # what the facts do not say: the candidate writes the text
    optional: bool  # its field is not required: a missing answer can stay blank (shown by draft)
    warnings: list[str]  # the judge's: shown to the candidate, they never block the gate
    base_answer: str | None  # the base answer code copied it from, citing no fact
    formal: bool  # a letter's: its company is very formal, so it closes formally


class CvChangeView(BaseModel):
    id: int
    op: str  # reorder, reword, drop or intro
    path: str
    old_text: str  # an intro's: the contract's
    new_text: str | None  # as drafted; none for a drop
    edited_text: str | None
    old_items: list[str] | None  # a reorder's list, before and after
    new_items: list[str] | None
    facts: list[CitedFact]  # a reword's or an intro's
    status: AnswerStatus


class Draft(BaseModel):
    application_id: int
    offer_id: int
    title: str
    company: str
    state: ApplicationState
    draft_error: str | None
    answers: list[Answer]
    cv_headline: str | None  # none: the CV source's
    cv_photo: str | None  # with, without, unknown; none: no tailoring
    cv_photo_reason: str | None
    cv_warning: str | None  # of the CV the last fill rendered (applai.texts.cv_tailoring)
    cv_changes: list[CvChangeView]
    resolved: bool  # every answer accepted or edited and every CV change decided


class NotFound(Exception):
    """No such application of the candidate, or no such answer of the application."""


class GateRefused(Exception):
    """The application is not drafted, or an answer is not accepted nor edited yet."""


class InvalidPassage(Exception):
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


def _application(session: Session, user_id: int, application_id: int) -> Application:
    application = session.get(Application, application_id)
    if application is None or application.user_id != user_id:
        raise NotFound(application_id)
    return application


def _answers(session: Session, application: Application) -> list[DraftAnswer]:
    """The answers the application's gate reads: a later gate's, its page's only."""
    page = gate_page(session, application)
    query = select(DraftAnswer).where(DraftAnswer.application_id == application.id)
    answers = session.scalars(query.order_by(DraftAnswer.field_index, DraftAnswer.id))
    return [answer for answer in answers if page is None or answer.field_index in page]


def refuse_earlier(session: Session, application: Application, answer: DraftAnswer) -> None:
    """Raise GateRefused for an answer an earlier answers gate checked: its labels stay."""
    page = gate_page(session, application)
    if page is not None and answer.field_index not in page:
        raise GateRefused(f"Answer {answer.id} was checked at an earlier answers gate.")


def _resolved(answer: DraftAnswer, fields: list[dict[str, Any]]) -> bool:
    """Accepted or edited, or cleared while its field is still optional."""
    cleared = answer.status == AnswerStatus.CLEARED and optional(fields, answer.field_index)
    return answer.status in _RESOLVED or cleared


def judge_warnings(judge_issues: list[dict[str, Any]] | None) -> list[str]:
    """One warning per sentence the judge flagged, numbered from 1, and per issue on the whole
    answer (sentence None, judge_answer:<code>); one when it did not check.

    An answer the judge did not check (its run failed or has not run) must not read as clean.
    """
    if judge_issues is None:
        return [NOT_JUDGED]
    return [f"judge_answer:{issue['reason']}" if issue["sentence"] is None
            else f"judge_sentence:{issue['sentence'] + 1} — {issue['reason']}" if issue["reason"]
            else f"judge_unsupported:{issue['sentence'] + 1}"
            for issue in judge_issues]  # fmt: skip


def answer_view(answer: DraftAnswer, profile: Profile, field_optional: bool = False) -> Answer:
    """An answer as the candidate reads it: each sentence with the text of its facts, and the
    judge's warnings. field_optional says its field is not required: only draft needs it, for a
    missing answer; a decision's answer is never missing."""
    facts = {fact.id: fact.text for fact in profile.facts}
    sentences = [
        Sentence(text=sentence_text(s["text"]),
                 facts=[CitedFact(id=i, text=facts.get(i)) for i in s["facts"]])
        for s in answer.sentences
    ]  # fmt: skip
    return Answer(id=answer.id, kind=answer.kind, field_index=answer.field_index,
                  label=answer.label, sentences=sentences, text=answer.text,
                  edited_text=answer.edited_text, status=AnswerStatus(answer.status),
                  missing=answer.missing, optional=field_optional,
                  warnings=judge_warnings(answer.judge_issues),
                  base_answer=answer.base_answer, formal=answer.formal)  # fmt: skip


def _cv_changes(session: Session, application_id: int) -> list[CvChange]:
    query = select(CvChange).where(CvChange.application_id == application_id)
    return list(session.scalars(query.order_by(CvChange.id)))


def cv_change_view(change: CvChange, profile: Profile) -> CvChangeView:
    """A CV change as the candidate reads it: a reorder's lists, the text of a reword's facts."""
    facts = {fact.id: fact.text for fact in profile.facts}
    reorder = change.op == "reorder"
    return CvChangeView(
        id=change.id, op=change.op, path=change.path, old_text=change.old_text,
        new_text=change.new_text, edited_text=change.edited_text,
        old_items=json.loads(change.old_text) if reorder else None,
        new_items=json.loads(change.new_text or "[]") if reorder else None,
        facts=[CitedFact(id=i, text=facts.get(i)) for i in change.facts],
        status=AnswerStatus(change.status),
    )  # fmt: skip


def draft(session: Session, user_id: int, application_id: int, profile: Profile) -> Draft:
    """The application's drafted answers, in the order of its form, and its CV tailoring. A
    later gate shows its page's answers only, and no CV: the first gate decided it.

    Raises NotFound.
    """
    application = _application(session, user_id, application_id)
    offer = session.get_one(Offer, application.offer_id)
    rows, fields = _answers(session, application), application.form_fields or []
    answers = [
        answer_view(answer, profile, optional(fields, answer.field_index)) for answer in rows
    ]
    cv = gate_page(session, application) is None
    changes = [cv_change_view(c, profile) for c in _cv_changes(session, application_id) if cv]
    resolved = all(_resolved(answer, fields) for answer in rows)
    return Draft(application_id=application.id, offer_id=offer.id, title=offer.title,
                 company=offer.company, state=ApplicationState(application.state),
                 draft_error=application.draft_error, answers=answers,
                 cv_headline=application.cv_headline if cv else None,
                 cv_photo=application.cv_photo if cv else None,
                 cv_photo_reason=application.cv_photo_reason if cv else None, cv_changes=changes,
                 cv_warning=application.cv_warning if cv else None,
                 resolved=resolved and all(c.status != AnswerStatus.PENDING for c in changes),
                 )  # fmt: skip


def decide(
    session: Session, user_id: int, application_id: int, answer_id: int, request: AnswerRequest
) -> DraftAnswer:
    """Record the candidate's decision on an answer as a label, and set the answer's status.

    A rejected answer stays rejected until it is drafted again: it can be rejected again or
    edited, not accepted, which would accept the text the candidate rejected; a missing answer,
    which has no text, is not accepted either: the candidate writes it, or leaves it blank
    (clear) when its field is optional, which is no correction. A label names its
    answer; a reject's keeps the text rejected. Accepting an edited answer changes nothing: the
    edit stays, and so does its label. Rejecting again an answer whose redraft failed
    is a retry: its label takes the new reason, and no second label is recorded. Raises
    NotFound, and GateRefused when its texts are closed (not drafted, or by hand and ended) or
    a rejected or missing answer is accepted.
    """
    application = _application(session, user_id, application_id)
    answer = session.get(DraftAnswer, answer_id)
    if answer is None or answer.application_id != application.id:
        raise NotFound(answer_id)
    if not drafts_open(application):  # drafted, or by hand (applai.apply.by_hand)
        raise GateRefused(f"Application {application_id} is {application.state}, not drafted.")
    refuse_earlier(session, application, answer)
    if answer.status == AnswerStatus.REJECTED and request.decision == AnswerDecision.ACCEPT:
        raise GateRefused(f"Answer {answer_id} was rejected: edit it or reject it again.")
    if answer.status == AnswerStatus.MISSING and request.decision == AnswerDecision.ACCEPT:
        raise GateRefused(f"Answer {answer_id} has no text: write it.")
    if answer.status == AnswerStatus.CLEARED and request.decision == AnswerDecision.ACCEPT:
        raise GateRefused(f"Answer {answer_id} was cleared: write it or leave it cleared.")
    if request.decision == AnswerDecision.CLEAR:
        if answer.status == AnswerStatus.CLEARED:
            return answer  # a retry: the label stays single
        fields = application.form_fields or []
        if answer.status != AnswerStatus.MISSING or not optional(fields, answer.field_index):
            raise GateRefused(f"Answer {answer_id} is not a missing answer of an optional field.")
    rejects = request.decision == AnswerDecision.REJECT
    if rejects and answer.status == AnswerStatus.REJECTED:
        query = select(Label).where(Label.answer_id == answer.id).order_by(Label.id.desc())
        last = session.scalars(query.limit(1)).first()
        if last and last.decision == AnswerStatus.REJECTED and last.rejected_text == answer.text:
            last.note = request.reason
            session.flush()
            return answer
    if answer.status == AnswerStatus.EDITED and request.decision == AnswerDecision.ACCEPT:
        return answer  # the edit stands, with its correction label
    edited = request.text.strip() if request.text else None
    answer.status, answer.edited_text = _STATUS[request.decision], edited
    session.add(
        Label(user_id=user_id, offer_id=application.offer_id, application_id=application.id,
              level=ANSWERS_LEVEL, decision=_STATUS[request.decision], reasons=[],
              note=request.reason, correction=request.decision in _CORRECTIONS,
              diff=word_diff(answer.text, edited) if edited else None, answer_id=answer.id,
              rejected_text=answer.text if rejects else None)
    )  # fmt: skip
    session.flush()
    return answer


class FormalRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    formal: bool


def set_formal(
    session: Session, user_id: int, application_id: int, answer_id: int, formal: bool
) -> DraftAnswer:
    """Set whether a letter's company is very formal, and swap its closing line for the one that
    goes with it, in the text drafted and in the candidate's edit, without drafting it again.
    Raises NotFound, and GateRefused when the answer is not a letter or its texts are closed."""
    application = _application(session, user_id, application_id)
    answer = session.get(DraftAnswer, answer_id)
    if answer is None or answer.application_id != application.id:
        raise NotFound(answer_id)
    if not drafts_open(application):
        raise GateRefused(f"Application {application_id} is {application.state}, not drafted.")
    if answer.kind != COVER_LETTER:
        raise GateRefused(f"Answer {answer_id} is not a cover letter.")
    refuse_earlier(session, application, answer)
    if answer.formal != formal:
        offer = session.get_one(Offer, application.offer_id)
        language = offer_language(offer.title, offer.description, ("fr", "en"),
                                  application.copilot_language)  # fmt: skip
        old, new = letter_closing(language, answer.formal), letter_closing(language, formal)
        answer.text = _swap_line(answer.text, old, new)
        if answer.edited_text is not None:
            answer.edited_text = _swap_line(answer.edited_text, old, new)
        answer.formal = formal
        session.flush()
    return answer


def _swap_line(text: str, old: str, new: str) -> str:
    """text with its last line equal to old replaced by new; as it was when it has none."""
    lines = text.split("\n")
    for index in range(len(lines) - 1, -1, -1):
        if lines[index].strip() == old:
            lines[index] = new
            break
    return "\n".join(lines)


def check_answers(
    session: Session, user_id: int, application_id: int, actor: Actor = Actor.CANDIDATE
) -> None:
    """Move a drafted application whose every answer is resolved to answers_checked: accepted
    or edited, or cleared while its field is optional. actor is the candidate, or fast apply
    (applai.apply.fast_apply).

    Raises NotFound, GateRefused, and the orchestrator's TransitionError.
    """
    application = _application(session, user_id, application_id)
    if application.state != ApplicationState.DRAFTED:
        raise GateRefused(f"Application {application_id} is {application.state}, not drafted.")
    fields = application.form_fields or []
    left = [a.label for a in _answers(session, application) if not _resolved(a, fields)]
    if left:
        raise GateRefused(f"Accept or edit every answer first: {len(left)} left.")
    pending = [c for c in _cv_changes(session, application_id) if c.status == AnswerStatus.PENDING]
    if pending:
        raise GateRefused(f"Decide every CV change first: {len(pending)} left.")
    close_gate(session, application, actor)


def close_gate(session: Session, application: Application, actor: Actor) -> None:
    """Move a drafted application to answers_checked as actor, forgetting its draft's error; the
    caller checked its answers (check_answers), or copilot needs none checked (apply.copilot).

    Raises the orchestrator's TransitionError.
    """
    move(session, application, ApplicationState.ANSWERS_CHECKED, actor)
    application.draft_error = application.rewrite_state = None
    if application.form_failed_page is not None:  # a stored page's: it can't be posted again
        application.form_url_error = application.form_failed_page = None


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


def _answer_label(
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
    refill: Refill | None = None,
) -> Draft:
    """Draft again each text with a remark (or every text given only an instruction, but an
    answer copied from a base answer: no model writes it unasked).

    Refuses with InvalidPassage (422) before drafting anything if a passage is missing from
    its text, or overlaps another of its only_passage remarks. Kept remarks become writing
    rules before Drafting runs, so a failed Drafting run still keeps them and posting the same
    rewrite again creates no duplicate rule. Each remark is stored as a correction label at the
    answers level once its text succeeds; on failure, that text keeps its previous version,
    draft_error shows on the application, and posting the same rewrite again skips texts
    already rewritten. Remarks with only_passage have their passages alone drafted again
    (applai.texts.adjust); refill, if handed in, gives the page each new text in the
    transaction that stores it."""
    with runner.lock(DRAFTING, application_id=application_id):
        key = rewrite_key(request)
        with Session(database) as session, session.begin():
            application = _application(session, user_id, application_id)
            if not drafts_open(application, copilot=True):  # drafted, by hand, or copilot
                raise GateRefused(
                    f"Application {application_id} is {application.state}, not drafted."
                )
            current = _answers(session, application)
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
                items = by_answer.get(aid, [])
                if any(r.passage not in shown for r in items):
                    raise InvalidPassage(f"Passage not found in answer {aid}.")
                if items and items[0].only_passage and overlap(shown, [r.passage for r in items]):
                    raise InvalidPassage(f"Passages overlap in answer {aid}.")
            kept = [r for r in request.remarks if r.keep]
            if kept and not rules_saved:
                session.add_all(
                    WritingRule(user_id=user_id, application_id=application.id,
                                passage=r.passage, text=r.text) for r in kept
                )  # fmt: skip
                rules_saved = True
                application.rewrite_state = {"key": key, "done": sorted(done), "rules_saved": True}
        errors: list[str] = []
        for aid in remaining:
            items = by_answer.get(aid, [])
            said = [{"passage": r.passage, "text": r.text} for r in items]
            asked = Asked(aid, said, request.instruction, any(r.only_passage for r in items))

            def _record(
                session: Session, app: Application, answer: DraftAnswer, before: str,
                *, remarks: list[Remark] = items,
            ) -> None:  # fmt: skip
                if refill is not None:  # first: it may take the database's write lock
                    refill(session, app, answer)
                labels = (
                    [_answer_label(app, answer.id, before, REMARK_DECISION, r.text,
                                   passage=r.passage, keep=r.keep) for r in remarks]
                    if remarks
                    else [_answer_label(app, answer.id, before, AnswerStatus.REJECTED,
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
                errors.append(str(error))
            except Exception as error:
                _set_draft_error(
                    database, application_id, type(error).__name__, key, done, rules_saved
                )
                raise
        if errors:
            message = "; ".join(errors)
            _set_draft_error(database, application_id, message, key, done, rules_saved)
            raise DraftingError(message)
        with Session(database) as session, session.begin():
            application = session.get_one(Application, application_id)
            if drafts_open(application, copilot=True):
                application.draft_error, application.rewrite_state = kept_error(application), None
            return draft(session, user_id, application_id, profile)


class WritingRuleView(BaseModel):
    """One writing rule as Settings shows it: passage, text, date, and its application (none,
    and an empty passage, for a general rule)."""

    id: int
    passage: str
    text: str
    application_id: int | None
    title: str | None
    company: str | None
    created_at: datetime

    @field_serializer("created_at")
    def _utc(self, value: datetime) -> str:
        return value.replace(tzinfo=UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class WritingRuleUpdate(BaseModel):
    """The text of a new general writing rule, or the edited text of any rule."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=2000)

    @model_validator(mode="after")
    def _not_blank(self) -> "WritingRuleUpdate":
        self.text = self.text.strip()
        if not self.text:
            raise ValueError("a writing rule needs a non-empty text")
        return self


def _rule_view(rule: WritingRule, offer: Offer | None) -> WritingRuleView:
    return WritingRuleView(id=rule.id, passage=rule.passage, text=rule.text,
                           application_id=rule.application_id,
                           title=offer.title if offer else None,
                           company=offer.company if offer else None,
                           created_at=rule.created_at)  # fmt: skip


def writing_rules(session: Session, user_id: int) -> list[WritingRuleView]:
    """The candidate's writing rules, general ones included, newest first."""
    rows = session.execute(
        select(WritingRule, Offer)
        .outerjoin(Application, WritingRule.application_id == Application.id)
        .outerjoin(Offer, Application.offer_id == Offer.id)
        .where(WritingRule.user_id == user_id)
        .order_by(WritingRule.created_at.desc(), WritingRule.id.desc())
    ).all()
    return [_rule_view(rule, offer) for rule, offer in rows]


def _rule(session: Session, user_id: int, rule_id: int) -> WritingRule:
    rule = session.get(WritingRule, rule_id)
    if rule is None or rule.user_id != user_id:
        raise NotFound(rule_id)
    return rule


def edit_writing_rule(
    session: Session, user_id: int, rule_id: int, request: WritingRuleUpdate
) -> WritingRuleView:
    """Replace the text of one writing rule of the candidate. Raises NotFound."""
    rule = _rule(session, user_id, rule_id)
    rule.text = request.text
    session.flush()
    if rule.application_id is None:
        return _rule_view(rule, None)
    offer = session.get_one(Offer, session.get_one(Application, rule.application_id).offer_id)
    return _rule_view(rule, offer)


def add_writing_rule(session: Session, user_id: int, request: WritingRuleUpdate) -> WritingRuleView:
    """Add a general writing rule: no application, an empty passage; Drafting follows it."""
    rule = WritingRule(user_id=user_id, application_id=None, passage="", text=request.text)
    session.add(rule)
    session.flush()
    return _rule_view(rule, None)


def delete_writing_rule(session: Session, user_id: int, rule_id: int) -> None:
    """Delete one writing rule of the candidate. Raises NotFound."""
    session.delete(_rule(session, user_id, rule_id))
    session.flush()


class HeadlineRequest(BaseModel):
    """The candidate's own title line for the CV."""

    model_config = ConfigDict(extra="forbid")

    text: str = Field(max_length=200)


class PhotoRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    photo: Literal["with", "without"]


def cv_draft(session: Session, user_id: int, aid: int, copilot: bool = False) -> Application:
    """The application, drafted, its CV decided at this gate, for a decision on its CV; with
    copilot, one copilot took passes too till sent or dropped (its headline, #1095)."""
    application = _application(session, user_id, aid)
    if copilot and application.copilot_at is not None and drafts_open(application, copilot):
        return application
    if application.state != ApplicationState.DRAFTED:
        raise GateRefused(f"Application {aid} is {application.state}, not drafted.")
    if gate_page(session, application) is not None:
        raise GateRefused(f"Application {aid}'s CV was checked at an earlier gate.")
    return application


def _tailored_draft(session: Session, user_id: int, application_id: int) -> Application:
    """The application, drafted and with a CV tailoring, for a decision on its CV."""
    application = cv_draft(session, user_id, application_id)
    if application.cv_photo is None:
        raise GateRefused(f"Application {application_id} has no CV tailoring.")
    return application


def cv_label(application: Application, decision: str, correction: bool, **more: Any) -> Label:
    return Label(user_id=application.user_id, offer_id=application.offer_id,
                 application_id=application.id, level=CV_LEVEL, decision=decision, reasons=[],
                 correction=correction, **more)  # fmt: skip


def decide_cv_change(
    session: Session, user_id: int, application_id: int, change_id: int, request: AnswerRequest
) -> CvChange:
    """Record the candidate's decision on a CV change as a label, and set its status.

    Only a reword and an intro have a text to edit; a rejected intro gives back the contract's.
    A decision can be changed until the answers gate closes. Raises NotFound, and GateRefused
    when the application is not drafted or the edit is not of a reword nor an intro.
    """
    application = _tailored_draft(session, user_id, application_id)
    change = session.get(CvChange, change_id)
    if change is None or change.application_id != application.id:
        raise NotFound(change_id)
    if request.decision == AnswerDecision.EDIT and change.op not in ("reword", "intro"):
        raise GateRefused(
            f"Change {change_id} is a {change.op}: only a reword and an intro have a text."
        )
    edited = request.text.strip() if request.text else None
    change.status, change.edited_text = _STATUS[request.decision], edited
    diff = word_diff(change.new_text or "", edited) if edited else None
    session.add(cv_label(application, _STATUS[request.decision],
                         request.decision != AnswerDecision.ACCEPT, note=request.reason,
                         diff=diff))  # fmt: skip
    session.flush()
    return change


def edit_cv_headline(
    session: Session, user_id: int, application_id: int, request: HeadlineRequest,
    data_dir: Path, profile: Profile,
) -> Application:  # fmt: skip
    """Replace the CV's title line with the candidate's, a correction. The rules the agent's
    headline obeys hold, one line on the CV among them: GateRefused says which one it breaks.
    An application without a CV tailoring gets one holding only this title line, no photo, as
    the untailored CV: a right title never needs the agent."""
    application = cv_draft(session, user_id, application_id, copilot=True)
    text = request.text.strip()
    offer = session.get_one(Offer, application.offer_id)
    if problem := headline_problem(text, offer.company) or title_line_problem(
        data_dir, profile, offer, application, text
    ):
        raise GateRefused(f"The headline {problem}.")
    before = application.cv_headline or ""
    if application.cv_photo is None:
        application.cv_photo, application.cv_warning = "without", None
    application.cv_headline = text
    session.add(cv_label(application, AnswerStatus.EDITED, True, diff=word_diff(before, text)))
    session.flush()
    return application


def switch_cv_photo(
    session: Session, user_id: int, application_id: int, request: PhotoRequest
) -> Application:
    """Set the CV's photo choice to with or without: the candidate's, a correction when it
    differs from the choice kept."""
    application = _tailored_draft(session, user_id, application_id)
    session.add(cv_label(application, request.photo, request.photo != application.cv_photo))
    application.cv_photo = request.photo
    session.flush()
    return application
