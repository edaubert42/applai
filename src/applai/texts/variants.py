# pyright: reportPrivateUsage=false
"""Three variants of one drafted answer, on the candidate's request; the one picked becomes it.

One Drafting run writes VARIANTS versions of the answer, each from another angle
(VARIANTS_PROMPT). Each passes the checks every drafted text passes, its citations (ADR 0008),
its length and a letter's structure, or it is dropped and the run's outcome says why; with
fewer than KEPT left, the ask fails, draft_error shows and nothing is stored. The judge reads
those kept. They are stored on the application (answer_variants), by answer, until one is
picked: it becomes the answer's text, with the one correction label a rewrite with an
instruction records, and the variants go; on copilot past drafted, the page gets it
(applai.apply.code_refill). Picking none keeps the answer as it is. Open where a rewrite
is (drafts_open, copilot=True); an ask and a pick hold Drafting's lock on the application, so
they never overlap.
"""

import json
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner, AgentSpec
from applai.models import AgentRun, Application, DraftAnswer, Offer
from applai.profile import Profile
from applai.texts import correct as c
from applai.texts import drafting as d
from applai.texts.adjust import FileNotReady, Refill, kept_error
from applai.texts.cv_tailoring import REFUSED
from applai.texts.draft.agent import (
    _PARAGRAPHS,
    _SENTENCES,
    AGENT,
    _object,
    drafting_spec,
    prompt_edits,
    prompt_writing_rules,
    prompt_written,
)
from applai.texts.draft.answer import (
    COVER_LETTER,
    AnswerStatus,
    answer_text,
    paragraphed,
)
from applai.texts.draft.checks import DraftingError, _run_id, check
from applai.texts.draft.company import company_facts, prompt_company_facts
from applai.texts.draft.judge import judge_answers
from applai.texts.draft.opening import flag_opening, prompt_openings
from applai.texts.gate.decision import GateRefused, NotFound, owned_application
from applai.texts.gate.rewrite import answer_label

VARIANTS, KEPT = 3, 2  # the versions asked, and the fewest an ask keeps
VARIANTS_PROMPT = """
variants, when given: the candidate asks for 3 versions of that field's text, to pick the one
they prefer; text is the current one, and instruction, when given, what they ask of every
version. Answer variants alone: 3 versions, each from a different angle (another project, fact
or motive put first), each written under that field's rules above, as its answer or its
cover_letter would be, each sentence citing its facts.
"""


class VariantsRequest(BaseModel):
    """An ask for variants of one answer, with what the candidate asks of every version."""

    model_config = ConfigDict(extra="forbid")

    instruction: str | None = Field(default=None, max_length=2000)

    @field_validator("instruction")
    @classmethod
    def _blank_is_none(cls, instruction: str | None) -> str | None:
        return instruction.strip() or None if instruction else None


class Variant(BaseModel):
    """One version as the candidate reads it: each sentence with its facts, the judge's warnings."""

    text: str
    sentences: list[c.Sentence]
    warnings: list[str]


@dataclass(frozen=True)
class On:
    """The answer an ask or a pick is on, of the candidate's application."""

    user_id: int
    application_id: int
    answer_id: int
    variant: int = 0  # the one a pick takes, from 0


def _open_answer(session: Session, on: On) -> tuple[Application, DraftAnswer]:
    """The application and its answer, whose texts are open. Raises NotFound and GateRefused."""
    application = owned_application(session, on.user_id, on.application_id)
    answer = session.get(DraftAnswer, on.answer_id)
    if answer is None or answer.application_id != application.id:
        raise NotFound(on.answer_id)
    if not d.drafts_open(application, copilot=True):
        why = f"Application {application.id} is {application.state}: texts closed."
        raise GateRefused(why, "refused_texts_closed")
    c.refuse_earlier(session, application, answer)
    return application, answer


def _spec(spec: AgentSpec, letter: bool, asked: dict[str, Any]) -> AgentSpec:
    """Drafting's spec for its one text, asking for VARIANTS versions of it instead."""
    item = _PARAGRAPHS if letter else _SENTENCES
    many = {"type": "array", "items": item, "minItems": VARIANTS, "maxItems": VARIANTS}
    sent = json.loads(spec.input) | {"variants": asked}
    return spec.model_copy(
        update={
            "system_prompt": spec.system_prompt + VARIANTS_PROMPT,
            "json_schema": _object({"variants": many}),
            "input": json.dumps(sent, ensure_ascii=False, indent=2),
        }
    )


def ask(
    runner: AgentRunner, database: Engine, on: On, request: VariantsRequest, profile: Profile
) -> list[Variant]:
    """Draft VARIANTS versions of an answer and store those kept (this module's docstring).
    Raises NotFound, GateRefused, AlreadyRunning, and AgentError and DraftingError, recorded as
    draft_error: then nothing is stored."""
    with runner.lock(AGENT, application_id=on.application_id):
        try:
            stored = _drafted(runner, database, on, request, profile)
            with Session(database) as session, session.begin():
                application = session.get_one(Application, on.application_id)
                if not d.drafts_open(application, copilot=True):
                    why = f"Application {on.application_id} was closed meanwhile."
                    raise DraftingError(why, "refused_texts_closed")
                variants = application.answer_variants or {}
                application.answer_variants = variants | {str(on.answer_id): stored}
                application.draft_error = kept_error(application)
                company = company_facts(session, on.application_id)
        except (AgentError, DraftingError) as error:
            _record(database, on, error)
            raise
    return [_view(version, profile, company) for version in stored["versions"]]


def _record(database: Engine, on: On, error: Exception) -> None:
    """Keep error as the application's draft_error while its texts are open."""
    with Session(database) as session, session.begin():
        application = session.get_one(Application, on.application_id)
        if d.drafts_open(application, copilot=True):
            application.draft_error = str(error)


def _drafted(
    runner: AgentRunner, database: Engine, on: On, request: VariantsRequest, profile: Profile
) -> dict[str, Any]:
    """The variants to store: Drafting's run, its versions that pass the checks, judged."""
    with Session(database) as session:
        application, answer = _open_answer(session, on)
        offer = session.get_one(Offer, application.offer_id)
        sent = {"title": offer.title, "company": offer.company, "description": offer.description}
        fields, index, kind = application.form_fields or [], answer.field_index, answer.kind
        asked = {"field": index, "text": answer.edited_text or answer.text}
        if request.instruction:
            asked["instruction"] = request.instruction
        rules = prompt_writing_rules(session, on.user_id)
        edits = prompt_edits(session, on.user_id)
        lang, formal = application.copilot_language, answer.formal
        by_hand = application.by_hand_at is not None  # as a rewrite's
        written = prompt_written(session, application.id, index) if by_hand else None
        opens = (  # what a letter's opening is written from
            prompt_openings(session, application.id, kind == COVER_LETTER),
            prompt_company_facts(session, application.id, kind == COVER_LETTER),
        )
    letter, ids = kind == COVER_LETTER, (offer.id, on.application_id)
    questions, at = ([], index) if letter else ([index], None)
    spec = drafting_spec(
        sent, fields, questions, at, profile, None, None, rules, edits, lang, written, *opens
    )
    spec = _spec(spec, letter, asked)
    result = runner.run_agent(spec, database=database, offer_id=ids[0], application_id=ids[1])
    run_id = _run_id(result.run_id)
    kept, dropped = list[DraftAnswer](), list[str]()
    for n, version in enumerate(result.output["variants"], 1):
        sentences = paragraphed(version) if letter else version
        text = answer_text(kind, fields[index], sentences, sent, profile, lang, formal)
        try:  # each check marks the run's outcome with its refusal
            check(database, run_id, profile, [(kind, fields[index], sentences, text)])
        except DraftingError as error:
            dropped.append(f"variant {n}: {error}")
            continue
        row = DraftAnswer(application_id=on.application_id, sentences=sentences, kind=kind)
        row.field_index, row.text = index, text
        kept.append(row)
    if len(kept) < KEPT:
        raise DraftingError("; ".join(dropped))
    if dropped:  # the run kept the rest: a part refused, as CV tailoring's
        with Session(database) as session, session.begin():
            session.get_one(AgentRun, run_id).outcome = f"{REFUSED}: " + "; ".join(dropped)
    judge_answers(runner, database, *ids, kept, profile, fields, sent["company"] or "")
    with Session(database) as session:  # as shown now; the one picked is read again
        for row in kept:
            flag_opening(session, row, profile)
    versions = [
        {"text": v.text, "sentences": v.sentences, "judge_issues": v.judge_issues} for v in kept
    ]
    return {"run_id": run_id, "instruction": request.instruction, "versions": versions}


def _view(version: dict[str, Any], profile: Profile, company: dict[str, dict[str, str]]) -> Variant:
    sentences = c.cited_sentences(version["sentences"], profile, company)
    warnings = c.judge_warnings(version["judge_issues"])
    return Variant(text=version["text"], sentences=sentences, warnings=warnings)


def _picked(
    session: Session, on: On, profile: Profile
) -> tuple[Application, DraftAnswer, dict[str, Any], str]:
    """The application, its answer, its variants stored, and the text of the one picked, rendered
    now. Raises NotFound, and GateRefused when it has no such variant."""
    n = on.variant
    application, answer = _open_answer(session, on)
    stored = (application.answer_variants or {}).get(str(on.answer_id))
    if stored is None or not 0 <= n < len(stored["versions"]):
        why = f"Answer {on.answer_id} has no variant {n}: ask for them again."
        raise GateRefused(why, "refused_no_variant")
    offer = session.get_one(Offer, application.offer_id)
    sent = {"title": offer.title, "company": offer.company, "description": offer.description}
    text = answer_text(
        answer.kind,
        (application.form_fields or [])[answer.field_index],
        stored["versions"][n]["sentences"],
        sent,
        profile,
        application.copilot_language,
        answer.formal,
    )
    return application, answer, stored, text


def pick(runner: AgentRunner, database: Engine, on: On, refill: Refill, profile: Profile) -> None:
    """Make the answer's variant on.variant (from 0) its text, rendered now as the answer's
    formal and language are, pending, with one correction label, and clear its variants; refill
    hands the page the new text, made ready before with no session held. Raises NotFound,
    AlreadyRunning, GateRefused when it has no such variant, and DraftingError when the page
    cannot get it: then nothing changes, but a FileNotReady is kept as draft_error."""
    with runner.lock(AGENT, application_id=on.application_id):
        with Session(database) as session:
            _, answer, _, text = _picked(session, on, profile)
            seen = (answer.text, answer.edited_text, answer.status)
        try:
            refill.ready(on.answer_id, text)
            _store_picked(database, on, refill, profile, seen)
        except FileNotReady as error:
            _record(database, on, error)
            raise


def _store_picked(
    database: Engine, on: On, refill: Refill, profile: Profile, seen: tuple[str, str | None, str]
) -> None:
    """Store the variant picked, if the answer is still as seen before its file was made."""
    with Session(database) as session, session.begin():
        application, answer, stored, text = _picked(session, on, profile)  # before the first write
        version, before = stored["versions"][on.variant], answer.edited_text or answer.text
        if (answer.text, answer.edited_text, answer.status) != seen:
            why = f"Answer {on.answer_id} was changed while its variant was picked."
            raise DraftingError(why, "refused_changed")
        answer.agent_run_id, answer.sentences = stored["run_id"], version["sentences"]
        answer.text = text
        answer.judge_issues = version["judge_issues"]
        answer.status, answer.edited_text = AnswerStatus.PENDING, None
        answer.missing = answer.base_answer = None
        refill(session, application, answer, before)  # first write: it may take the write lock
        flag_opening(session, answer, profile)
        label = answer_label(
            application, answer.id, before, AnswerStatus.REJECTED, stored["instruction"]
        )
        session.add(label)
        application.draft_error = kept_error(application)  # a pick that failed before
        variants = (application.answer_variants or {}).items()
        application.answer_variants = {k: v for k, v in variants if k != str(on.answer_id)} or None
