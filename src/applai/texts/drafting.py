"""The Drafting agent: Opus writes the answers to a form's open questions and its cover letter.

Code picks the fields and the cover letter's slot (applai.texts.draft.fields). A form with
neither moves to drafted with no agent run. Each answer is a list of sentences, each citing the
facts it states; code checks every cited fact is in the profile, validated, and not of diffusion
never (ADR 0008), else nothing is stored, the run's outcome says why, and the application stays
form_captured with its draft_error. Only those facts reach the agent. A question no fact answers
gets what the facts do not say in place of sentences: it is stored with no text, missing, for the
candidate to write (applai.texts.correct). A question on the salary expected, the start date, where
the candidate lives, a work permit, or their current company or position is not sent: code copies
the profile's base answer, which cites no fact (applai.texts.draft.base), when it has one; but a
salary question on an internship or apprenticeship offer is missing, copied from nothing. Filling
answers a number field asking the salary (asks_figure). An answer's kinds, statuses, text and
length limits are applai.texts.draft.answer's: a run that misses a limit is refused. The cover
letter follows the candidate's base letter in its language, when the profile has one; before the
first one, facts about the company are read on the web (applai.texts.draft.company), which the
letter opens on and cites, and no other answer. Opus also
says whether the company is very formal (a draft without that answer is refused as malformed).
The language the candidate chose in the extension (copilot), Drafting receives as an input, and
writes in. The judge checks each sentence by its facts (draft.judge): its warnings are kept, never
blocking. CV tailoring runs last (applai.texts.cv_tailoring). An answer the candidate rejects is
drafted again alone, with their reason (redraft_answer). A page of a form read page by page
that asks open questions after an answers gate is drafted alone (gate_page): the judge reads
its answers only, and CV tailoring, decided at the first gate, does not run again. Drafting
names nothing that follows it (ADR 0018): its caller hands in a gate, run in the transaction
that moves the application to drafted, and starts what comes next (applai.pipeline). The agent,
its prompts and what it is sent are applai.texts.draft.agent's; what code checks of a run before
it is stored, applai.texts.draft.checks's.
"""

from collections.abc import Callable
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner, locked_subject
from applai.models import Application, DraftAnswer, Label, Offer, StateChange
from applai.models.contract import TRAINEESHIPS, offer_contract_type
from applai.orchestrator import (
    ANSWERS_REOPEN_STATES,
    ENDED_STATES,
    READ_AGAIN_STATES,
    Actor,
    ApplicationState,
    move,
)
from applai.profile import Profile
from applai.run_lock import RunLock
from applai.settings import SettingsError, cv_reword_bullets
from applai.texts.cv_tailoring import store, tailor_cv
from applai.texts.draft.agent import (
    AGENT,
    drafting_spec,
    prompt_edits,
    prompt_writing_rules,
    prompt_written,
)
from applai.texts.draft.answer import (
    COVER_LETTER,
    QUESTION,
    SHORT_LETTER_WORDS,
    AnswerStatus,
    answer_text,
    paragraphed,
)
from applai.texts.draft.base import SALARY, asks, base_answer, question_of
from applai.texts.draft.checks import Drafted, DraftingError, check
from applai.texts.draft.company import prompt_company_facts, read_company
from applai.texts.draft.fields import drafted_fields, last_page, page_range
from applai.texts.draft.judge import judge_answers
from applai.texts.draft.kept_texts import field_of, in_fields, place
from applai.texts.draft.opening import flag_opening, prompt_openings

# What a salary question on a traineeship leaves the candidate: their salary expected is a job's.
STIPEND = "Offre de stage ou d'alternance : le salaire souhaité du profil vaut pour un emploi."
# A gate the caller hands Drafting: it runs with the open session, on the application just
# moved to drafted, in that move's transaction (ADR 0018).
Gate = Callable[[Session, Application], None]
# Drafting started in the background, as a stage's caller hands it on (applai.pipeline), with the
# stage's lock of Drafting on the application, if it holds it.
Draft = Callable[[Engine, Path, AgentRunner, int, RunLock | None], None]
# A form read again, or a later page: the application was drafted before (StateChange.actor says).
_CAPTURED_AGAIN = StateChange.from_state.in_(READ_AGAIN_STATES) & (
    StateChange.to_state == ApplicationState.FORM_CAPTURED
)


def gate_page(session: Session, application: Application) -> range | None:
    """The indices of the fields a later answers gate is for: its form's last page, while a
    page posted after an answers gate, or met by the form_filler past those read
    (applai.form.review_form), is drafted and checked. None for the
    first gate, which reads the whole form, and for answers the candidate reopened
    (applai.api.form.reopen_answers) or a form they had read again (applai.texts.form_reader)
    since the last such page: every answer is theirs to correct again."""
    page = last_page(application.form_fields)
    if application.state not in (ApplicationState.FORM_CAPTURED, ApplicationState.DRAFTED):
        return None
    reopened = StateChange.from_state.in_(ANSWERS_REOPEN_STATES) & (
        StateChange.to_state == ApplicationState.DRAFTED)  # fmt: skip
    last = select(StateChange.actor).where(
        StateChange.application_id == application.id, _CAPTURED_AGAIN | reopened
    )  # the candidate's, but for a later page's
    last = last.order_by(StateChange.id.desc()).limit(1)
    if page is None or session.scalar(last) != Actor.FORM_CAPTURE:
        return None
    return page_range(application.form_fields or [], page)


def drafts_open(application: Application, copilot: bool = False) -> bool:
    """Whether the application's texts may be drafted again: drafted, or by hand (made in any
    state, applai.apply.by_hand) or on copilot for a rewrite (copilot), till sent or dropped."""
    if application.by_hand_at is not None or (copilot and application.copilot_at is not None):
        return application.state not in ENDED_STATES
    return application.state == ApplicationState.DRAFTED


def changed_code(application: Application, copilot: bool) -> str:
    """The code of a text not stored once drafted again: its texts closed meanwhile, or changed."""
    return "refused_changed" if drafts_open(application, copilot) else "refused_texts_closed"


def draft_application(
    runner: AgentRunner,
    database: Engine,
    application_id: int,
    profile: Profile,
    data_dir: Path | None = None,
    lock: RunLock | None = None,
    gate: Gate | None = None,
) -> list[DraftAnswer]:
    """Draft a form_captured application, store its answers and move it to drafted.

    Any failure, a failed run, a fact it may not cite or a gate that raises, is raised and
    kept as the application's draft_error; nothing is stored. Given the data directory, CV
    tailoring runs after the answers and is stored with them, except on copilot, which starts it
    at the click; it never fails Drafting. gate, if handed in, runs in the transaction of the move
    to drafted; nothing else follows. No session is held open while the agents run: move() refuses
    the application if another session moved it meanwhile.

    While Drafting runs on the application, another draft of it raises AlreadyRunning
    without calling the agent. lock is the caller's lock of Drafting on it, released at
    the end; without it, this takes one. A field answered already keeps its answer: a question
    the candidate pointed at after a failed Drafting (applai.apply.copilot_question), or a text
    from when the application was by hand (applai.texts.draft.kept_texts).
    """
    if lock is None:
        lock = runner.lock(AGENT, application_id=application_id)
    elif (lock.agent, lock.on) != (AGENT, locked_subject(application_id=application_id)):
        raise ValueError(f"the lock is not Drafting's on application {application_id}")
    with lock:
        return _draft_application(runner, database, application_id, profile, data_dir, gate)


def _draft_application(
    runner: AgentRunner,
    database: Engine,
    application_id: int,
    profile: Profile,
    data_dir: Path | None,
    gate: Gate | None,
) -> list[DraftAnswer]:
    with Session(database) as session, session.begin():
        application = session.get_one(Application, application_id)
        if application.state != ApplicationState.FORM_CAPTURED:
            raise DraftingError(f"application {application_id} is {application.state}")
        if application.copilot_taken_over_at is not None:  # queued before: no agent starts on it
            raise DraftingError(f"application {application_id} was taken over")
        offer = session.get_one(Offer, application.offer_id)
        sent = {"title": offer.title, "company": offer.company, "description": offer.description}
        offer_id, fields = offer.id, application.form_fields or []
        page = gate_page(session, application)
        place(session, application, page)  # its texts from when it was by hand, if it was
        answered = {a.field_index: a.kind for a in session.scalars(in_fields(application_id))}
        rules = prompt_writing_rules(session, application.user_id)
        edits = prompt_edits(session, application.user_id)
        language, copilot = application.copilot_language, application.copilot_at is not None
        again = select(StateChange.id).where(StateChange.application_id == application_id)
        drafted_before = session.scalar(again.where(_CAPTURED_AGAIN).limit(1)) is not None
    # Drafted before (a later page, a form read again): the CV was tailored then; copilot's:
    # tailored from the click on (applai.pipeline.cv_tailoring).
    cv_dir = data_dir if not drafted_before and not copilot else None
    questions, letter = drafted_fields(fields, page, COVER_LETTER in answered.values())
    items = ([i for i in questions if i not in answered], None if letter in answered else letter)
    try:
        reword_bullets = cv_reword_bullets(cv_dir) if cv_dir else False
        rows = draft_items(runner, database, offer_id, application_id, sent, fields, profile,
                           items, rules, edits, language)  # fmt: skip
    except Exception as error:
        _record(database, application_id, error)
        raise
    judge_answers(runner, database, offer_id, application_id, rows, profile, fields,
                  sent["company"] or "")  # fmt: skip
    tailored = None
    if cv_dir:
        tailored = tailor_cv(runner, database, cv_dir, application_id, profile, reword_bullets)
    try:
        with Session(database, expire_on_commit=False) as session, session.begin():
            application = session.get_one(Application, application_id)
            for row in rows:
                row.user_id = application.user_id
            session.add_all(rows)
            for row in rows:
                flag_opening(session, row, profile)
            if tailored:
                store(session, application, tailored)
            application.draft_error = None
            move(session, application, ApplicationState.DRAFTED, Actor.DRAFTING)
            if gate is not None:
                gate(session, application)
    except Exception as error:  # rolled back: the application stays form_captured
        _record(database, application_id, error)
        raise
    return rows


def _record(database: Engine, application_id: int, error: Exception) -> None:
    """Keep error as the application's draft_error: its message when it holds no candidate
    data, else its type's name."""
    known = isinstance(error, AgentError | DraftingError | SettingsError)
    record_failure(database, application_id, str(error) if known else type(error).__name__)


def draft_items(
    runner: AgentRunner,
    database: Engine,
    offer_id: int,
    application_id: int,
    offer: dict[str, str | None],
    fields: list[dict[str, Any]],
    profile: Profile,
    items: tuple[list[int], int | None],
    writing_rules: list[dict[str, str]] | None = None,
    edits: list[dict[str, str]] | None = None,
    language: str | None = None,
    written: list[dict[str, str]] | None = None,
) -> list[DraftAnswer]:
    """The answers drafted, not stored yet, of items (questions' indices, the letter's), in the
    language chosen, if any, knowing the texts written, if any (prompt_written); none, with no
    run, for none. A question a base answer answers
    (base_answer) gets its text copied by code, citing no fact, and is not sent to the agent; a
    salary question on an internship or apprenticeship offer, whose stipend the salary expected
    contradicts, is neither: it is missing, for the candidate to write.
    Raises DraftingError when refused, and then no answer is kept, copied ones neither."""
    questions, letter = items
    with Session(database) as session:
        held = session.get_one(Offer, offer_id)
        trainee = offer_contract_type(held.title, held.contract, held.description) in TRAINEESHIPS
    words = {i: question_of(fields[i]) for i in questions}
    stipend = {i for i in questions if trainee and asks(SALARY, words[i])}
    copied = {i: found for i in questions
              if i not in stipend and (found := base_answer(words[i], profile, language))
              and len(found[1]) <= (fields[i].get("max_chars") or len(found[1]))}  # fmt: skip
    rows = {i: DraftAnswer(application_id=application_id, agent_run_id=None, field_index=i,
                           label=words[i], kind=QUESTION, sentences=[], text=text,
                           base_answer=name, missing=None, edited_text=None, judge_issues=[],
                           formal=False)
            for i, (name, text) in copied.items()}  # fmt: skip
    for i in stipend:
        row = DraftAnswer(application_id=application_id, field_index=i, label=words[i])
        row.formal = False  # and no run: agent_run_id stays None
        rows[i] = _missing(row, STIPEND, fields)
    asked = [i for i in questions if i not in rows]
    if letter is not None:
        read_company(runner, database, application_id)
    if asked or letter is not None:
        drafted = _draft_by_agent(runner, database, offer_id, application_id, offer, fields,
                                  profile, (asked, letter), writing_rules, edits,
                                  language, written)  # fmt: skip
        rows |= {row.field_index: row for row in drafted}
    return [rows[i] for i in [*questions, *([] if letter is None else [letter])]]


def _draft_by_agent(
    runner: AgentRunner,
    database: Engine,
    offer_id: int,
    application_id: int,
    offer: dict[str, str | None],
    fields: list[dict[str, Any]],
    profile: Profile,
    items: tuple[list[int], int | None],
    writing_rules: list[dict[str, str]] | None,
    edits: list[dict[str, str]] | None,
    language: str | None,
    written: list[dict[str, str]] | None,
) -> list[DraftAnswer]:
    """draft_items' answers the agent drafts, in one run: at least one item."""
    questions, letter = items
    with Session(database) as session:
        openings = prompt_openings(session, application_id, letter is not None)
        company = prompt_company_facts(session, application_id, letter is not None)
    spec = drafting_spec(offer, fields, questions, letter, profile, writing_rules=writing_rules,
                         edits=edits, language=language, written=written,
                         openings=openings, company_facts=company)  # fmt: skip
    result = runner.run_agent(
        spec, database=database, offer_id=offer_id, application_id=application_id
    )
    answers = {i: _sentences_or_missing(result.output["answers"][str(i)]) for i in questions}
    missing = {i: reason for i, (_, reason) in answers.items() if reason is not None}
    drafted = [(i, QUESTION, sentences) for i, (sentences, reason) in answers.items() if not reason]
    if letter is not None:
        drafted.append((letter, COVER_LETTER, paragraphed(result.output["cover_letter"])))
    formal = letter is not None and bool(result.output["formal"])
    texts: dict[int, Drafted] = {}
    for i, kind, sentences in drafted:
        text = answer_text(kind, fields[i], sentences, offer, profile, language, formal)
        texts[i] = (kind, fields[i], sentences, text)
    run_id = check(database, result.run_id, profile, list(texts.values()))
    rows: list[DraftAnswer] = []
    for i in [*questions, *([] if letter is None else [letter])]:  # in the order drafted
        row = DraftAnswer(application_id=application_id, agent_run_id=run_id,
                          field_index=i, label=question_of(fields[i]), formal=False)  # fmt: skip
        if i in missing:
            rows.append(_missing(row, missing[i], fields))
            continue
        row.kind, _, row.sentences, row.text = texts[i]
        row.formal = row.kind == COVER_LETTER and formal
        rows.append(row)
    return rows


def _sentences_or_missing(
    drafted: list[dict[str, Any]] | dict[str, str],
) -> tuple[list[dict[str, Any]], str | None]:
    """An answer's sentences, or none and what the facts do not say."""
    return ([], drafted["missing"]) if isinstance(drafted, dict) else (drafted, None)


def optional(fields: list[dict[str, Any]], index: int) -> bool:
    """Whether the form's field at index is there and marked not required."""
    return 0 <= index < len(fields) and fields[index].get("required") is False


def _missing(answer: DraftAnswer, reason: str, fields: list[dict[str, Any]]) -> DraftAnswer:
    """The question's answer, set as one no fact backs: no sentence, no text, no judging.
    Cleared, not missing, when its field is optional: it stays blank and blocks nothing."""
    answer.kind, answer.sentences, answer.text, answer.missing = QUESTION, [], "", reason
    answer.status = AnswerStatus.CLEARED if optional(fields, answer.field_index) else (
        AnswerStatus.MISSING)  # fmt: skip
    answer.edited_text, answer.judge_issues = None, []
    return answer


def redraft_answer(
    runner: AgentRunner,
    database: Engine,
    answer_id: int,
    reason: str,
    profile: Profile,
    *,
    remarks: list[dict[str, str]] | None = None,
    instruction: str | None = None,
    require_rejected: bool = True,
    before_replace: Callable[[int, str], None] = lambda _id, _text: None,
    on_replace: Callable[[Session, Application, DraftAnswer, str], None] | None = None,
) -> DraftAnswer:
    """Draft one answer again with the candidate's reason, remarks or instruction, pending, or
    missing when no fact answers its question.

    The application's other answers are not touched, nor sent but on a by-hand application,
    whose texts are drafted one at a time (prompt_written). Citations are checked as in a
    full Drafting (ADR 0008), then the judge reads the new text; on failure the answer keeps
    its previous version. No session is held open while the agents run: the answer is replaced
    only if it was not changed meanwhile. on_replace runs in the same transaction as the update;
    before_replace is given the new text, checked, before it is judged.
    """
    with Session(database) as session:
        answer = session.get_one(DraftAnswer, answer_id)
        application = session.get_one(Application, answer.application_id)
        offer = session.get_one(Offer, application.offer_id)
        sent = {"title": offer.title, "company": offer.company, "description": offer.description}
        fields, index = application.form_fields or [], field_of(answer)
        shown = answer.text if require_rejected else (answer.edited_text or answer.text)
        before = (answer.text, answer.edited_text, answer.status)
        rejected: dict[str, Any] = {"field": index, "text": shown}
        if require_rejected or reason:
            rejected["reason"] = reason
        if remarks:
            rejected["remarks"] = remarks
        if instruction:
            rejected["instruction"] = instruction
        is_letter, offer_id, application_id = answer.kind == COVER_LETTER, offer.id, application.id
        rules = prompt_writing_rules(session, application.user_id)
        edits = prompt_edits(session, application.user_id)
        language, formal = application.copilot_language, answer.formal  # the letter keeps its own
        by_hand = application.by_hand_at is not None  # the pipeline's drafts all in one run
        written = prompt_written(session, application_id, index) if by_hand else None
        openings = prompt_openings(session, application_id, is_letter)
        company = prompt_company_facts(session, application_id, is_letter)
    questions, letter = ([], index) if is_letter else ([index], None)
    spec = drafting_spec(sent, fields, questions, letter, profile, rejected, writing_rules=rules,
                         edits=edits, language=language, written=written,
                         openings=openings, company_facts=company)  # fmt: skip
    result = runner.run_agent(
        spec, database=database, offer_id=offer_id, application_id=application_id
    )
    output = result.output
    sentences, missing = _sentences_or_missing(
        paragraphed(output["cover_letter"]) if is_letter else output["answers"][str(index)]
    )
    kind = COVER_LETTER if is_letter else QUESTION
    text = answer_text(kind, fields[index], sentences, sent, profile, language, formal)
    # a missing answer's text is empty
    run_id = check(database, result.run_id, profile, [(kind, fields[index], sentences, text)])
    before_replace(answer_id, text)
    # judged anew: the old text's warnings go
    judged = DraftAnswer(sentences=sentences, kind=kind, field_index=index)
    judge_answers(runner, database, offer_id, application_id, [judged], profile, fields,
                  sent["company"] or "")  # fmt: skip
    with Session(database, expire_on_commit=False) as session, session.begin():
        answer = session.get_one(DraftAnswer, answer_id)
        application = session.get_one(Application, answer.application_id)
        changed = (
            answer.status != AnswerStatus.REJECTED
            if require_rejected
            else (answer.text, answer.edited_text, answer.status) != before
        )
        if changed or answer.formal != formal or not drafts_open(application, not require_rejected):
            why = f"Answer {answer_id} was changed while it was drafted again."
            raise DraftingError(why, changed_code(application, not require_rejected))
        answer.agent_run_id, answer.sentences, answer.missing = run_id, sentences, None
        answer.text, answer.status, answer.edited_text = text, AnswerStatus.PENDING, None
        answer.base_answer = None  # the agent's now, were it copied from a base answer
        answer.judge_issues = judged.judge_issues
        if missing is not None:  # no fact answers it still: the candidate writes it
            _missing(answer, missing, fields)
        if on_replace is not None:
            on_replace(session, application, answer, shown)
        flag_opening(session, answer, profile)  # it writes: after on_replace, which may lock
    return answer


def redraft_short_letter(
    runner: AgentRunner, database: Engine, answer_id: int, profile: Profile
) -> DraftAnswer:
    """Draft a cover letter again in 150 to 200 words, and replace it, pending.

    Refuses a short letter of other than LETTER_PARAGRAPHS paragraphs, or outside
    SHORT_LETTER_WORDS words, or over its field's max_chars, or with invalid citations; on any
    failure the earlier letter, its status and its edited_text stay unchanged and no label is
    recorded. Only the drafted text is sent to the agent (ADR 0008); the label keeps it.
    """
    with Session(database) as session:
        answer = session.get_one(DraftAnswer, answer_id)
        application = session.get_one(Application, answer.application_id)
        if application.state != ApplicationState.DRAFTED:
            raise DraftingError(
                f"Application {application.id} is {application.state}, not drafted."
            )
        if answer.kind != COVER_LETTER:
            raise DraftingError(f"Answer {answer_id} is not a cover letter.")
        offer = session.get_one(Offer, application.offer_id)
        sent = {"title": offer.title, "company": offer.company, "description": offer.description}
        fields, index = application.form_fields or [], answer.field_index
        short = {"field": index, "text": answer.text}
        offer_id, application_id, formal = offer.id, application.id, answer.formal
        rules = prompt_writing_rules(session, application.user_id)
        edits = prompt_edits(session, application.user_id)
        language = application.copilot_language
        openings = prompt_openings(session, application_id)
        company = prompt_company_facts(session, application_id)
    spec = drafting_spec(sent, fields, [], index, profile, short=short, writing_rules=rules,
                         edits=edits, language=language, openings=openings,
                         company_facts=company)  # fmt: skip
    result = runner.run_agent(
        spec, database=database, offer_id=offer_id, application_id=application_id
    )
    sentences = paragraphed(result.output["cover_letter"])
    text = answer_text(COVER_LETTER, fields[index], sentences, sent, profile, language, formal)
    drafted: Drafted = (COVER_LETTER, fields[index], sentences, text)
    run_id = check(database, result.run_id, profile, [drafted], SHORT_LETTER_WORDS)
    judged = DraftAnswer(sentences=sentences, kind=COVER_LETTER, field_index=index)
    judge_answers(runner, database, offer_id, application_id, [judged], profile, fields,
                  sent["company"] or "")  # fmt: skip
    with Session(database, expire_on_commit=False) as session, session.begin():
        answer = session.get_one(DraftAnswer, answer_id)
        application = session.get_one(Application, answer.application_id)
        if (application.state != ApplicationState.DRAFTED or answer.kind != COVER_LETTER
                or answer.formal != formal):  # fmt: skip
            raise DraftingError(f"Answer {answer_id} was changed while it was drafted again.")
        session.add(
            Label(user_id=application.user_id, offer_id=application.offer_id,
                  application_id=application.id, level="answers", decision=AnswerStatus.REJECTED,
                  reasons=[], note="short", correction=True, answer_id=answer.id,
                  rejected_text=answer.text)  # the long letter, replaced below
        )  # fmt: skip
        answer.agent_run_id, answer.sentences, answer.text = run_id, sentences, text
        answer.status, answer.edited_text = AnswerStatus.PENDING, None
        answer.judge_issues = judged.judge_issues
        flag_opening(session, answer, profile)
    return answer


def record_failure(database: Engine, application_id: int, error: str) -> None:
    """Keep why Drafting failed on an application still form_captured, or by hand, not sent."""
    with Session(database) as session, session.begin():
        application = session.get_one(Application, application_id)
        by_hand = application.by_hand_at is not None and drafts_open(application)
        if application.state == ApplicationState.FORM_CAPTURED or by_hand:
            application.draft_error = error
