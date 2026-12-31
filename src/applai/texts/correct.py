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

from typing import Any

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import NO_FIELD, TAKEN_OVER, Application, DraftAnswer, Label, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.profile import Profile
from applai.text import word_diff as word_diff  # applai.apply.copilot_send's from here
from applai.texts.cv import offer_language
from applai.texts.draft.answer import (
    COVER_LETTER,
    AnswerStatus,
    letter_closing,
    sentence_text,
)
from applai.texts.draft.company import company_facts
from applai.texts.draft.kept_texts import in_fields
from applai.texts.drafting import (
    drafts_open,
    gate_page,
    optional,
)
from applai.texts.gate.cv import CvChangeView, cv_change_view, cv_changes
from applai.texts.gate.decision import (
    STATUS,
    AnswerDecision,
    AnswerRequest,
    CitedFact,
    GateRefused,
    NotFound,
    owned_application,
)

ANSWERS_LEVEL = "answers"
NOT_JUDGED = "not_judged"
_RESOLVED = (AnswerStatus.ACCEPTED, AnswerStatus.EDITED)
_CORRECTIONS = (AnswerDecision.EDIT, AnswerDecision.REJECT)  # clearing agrees: nothing was drafted


class Sentence(BaseModel):
    text: str
    facts: list[CitedFact]


class Answer(BaseModel):
    id: int
    kind: str  # question or cover_letter
    field_index: int
    label: str
    field_label: str | None = None  # the field's own, which label replaces with a question asked
    field_nth: int = 0  # how many fields of its page have that label before it
    sentences: list[Sentence]
    text: str  # as drafted
    edited_text: str | None
    status: AnswerStatus
    missing: str | None  # what the facts do not say: the candidate writes the text
    optional: bool  # its field is not required: a missing answer can stay blank (shown by draft)
    warnings: list[str]  # the judge's: shown to the candidate, they never block the gate
    base_answer: str | None  # the base answer code copied it from, citing no fact
    formal: bool  # a letter's: its company is very formal, so it closes formally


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


def gate_answers(session: Session, application: Application) -> list[DraftAnswer]:
    """The answers the application's gate reads: a later gate's, its page's only; never a text no
    field of the form takes (NO_FIELD)."""
    page = gate_page(session, application)
    query = in_fields(application.id)
    answers = session.scalars(query.order_by(DraftAnswer.field_index, DraftAnswer.id))
    return [answer for answer in answers if page is None or answer.field_index in page]


def refuse_earlier(session: Session, application: Application, answer: DraftAnswer) -> None:
    """Raise GateRefused for an answer an earlier answers gate checked: its labels stay; and for a
    text no field of the form takes (NO_FIELD)."""
    if answer.field_index == NO_FIELD:
        raise GateRefused(f"Answer {answer.id} is in no field of the form.")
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


def cited_sentences(
    sentences: list[dict[str, Any]], profile: Profile, company: dict[str, dict[str, str]]
) -> list[Sentence]:
    """A text's sentences, each with the text of the facts it cites, the candidate's or the
    company's (company: the application's, by id), and a company fact's page. One the profile or
    the application no longer has keeps its id alone."""
    known = {fact.id: CitedFact(id=fact.id, text=fact.text) for fact in profile.facts}
    for i, fact in company.items():
        known[i] = CitedFact(id=i, text=fact["text"], url=fact["url"])
    return [
        Sentence(
            text=sentence_text(s["text"]),
            facts=[known.get(i) or CitedFact(id=i, text=None) for i in s["facts"]],
        )
        for s in sentences
    ]


def answer_view(
    session: Session, answer: DraftAnswer, profile: Profile, field_optional: bool = False
) -> Answer:
    """An answer as the candidate reads it: its sentences with the facts they cite
    (cited_sentences), and the judge's warnings. field_optional says its field is not required:
    only draft needs it, for a missing answer; a decision's answer is never missing."""
    company = company_facts(session, answer.application_id)
    sentences = cited_sentences(answer.sentences, profile, company)
    return Answer(id=answer.id, kind=answer.kind, field_index=answer.field_index,
                  label=answer.label, sentences=sentences, text=answer.text,
                  edited_text=answer.edited_text, status=AnswerStatus(answer.status),
                  missing=answer.missing, optional=field_optional,
                  warnings=judge_warnings(answer.judge_issues),
                  base_answer=answer.base_answer, formal=answer.formal)  # fmt: skip


def draft(session: Session, user_id: int, application_id: int, profile: Profile) -> Draft:
    """The application's drafted answers, in the order of its form, and its CV tailoring. A
    later gate shows its page's answers only, and no CV: the first gate decided it.

    Raises NotFound.
    """
    application = owned_application(session, user_id, application_id)
    offer = session.get_one(Offer, application.offer_id)
    rows, fields = gate_answers(session, application), application.form_fields or []
    answers = [
        answer_view(session, answer, profile, optional(fields, answer.field_index))
        for answer in rows
    ]
    shown = [(f["label"], f.get("page")) for f in application.fields_to_fill]  # added blocks too
    at = {read: index for index, read in application.read_at.items()}
    for view in answers:
        if (n := at.get(view.field_index)) is not None:
            view.field_label, view.field_nth = shown[n][0], shown[:n].count(shown[n])
    cv = gate_page(session, application) is None
    changes = [cv_change_view(c, profile) for c in cv_changes(session, application_id) if cv]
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
    application = owned_application(session, user_id, application_id)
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
    answer.status, answer.edited_text = STATUS[request.decision], edited
    session.add(
        Label(user_id=user_id, offer_id=application.offer_id, application_id=application.id,
              level=ANSWERS_LEVEL, decision=STATUS[request.decision], reasons=[],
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
    application = owned_application(session, user_id, application_id)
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

    Raises NotFound, GateRefused (TAKEN_OVER, a code the page words, once the candidate took the
    form over in its tab), and the orchestrator's TransitionError.
    """
    application = owned_application(session, user_id, application_id)
    if application.state != ApplicationState.DRAFTED:
        raise GateRefused(f"Application {application_id} is {application.state}, not drafted.")
    if application.copilot_taken_over_at is not None:  # nothing would plan its fill
        raise GateRefused(TAKEN_OVER)
    fields = application.form_fields or []
    left = [a.label for a in gate_answers(session, application) if not _resolved(a, fields)]
    if left:
        raise GateRefused(f"Accept or edit every answer first: {len(left)} left.")
    pending = [c for c in cv_changes(session, application_id) if c.status == AnswerStatus.PENDING]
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
