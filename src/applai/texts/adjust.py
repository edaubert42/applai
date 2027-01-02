# pyright: reportPrivateUsage=false
"""A text adjusted on the candidate's request (gate.rewrite.rewrite), whole or by passages.

A rewrite opens where drafts_open(application, copilot=True) holds; past drafted, on copilot, its
caller hands the page the new text. An answer's remarks with only_passage (all of its remarks
or none; their passages apart) have Drafting write each passage alone again, one run each,
given the whole text, and the room it leaves in a box with a max_chars (_passage_spec); once
every passage has its new words, code puts each in its passage's place, the rest of the text the
same byte for byte. Their sentences take the place of those each passage holds whole, for the
facts they cite; each run's citations pass ADR 0008, and the final text the checks every drafted
text passes: the whole text's length, and a letter's structure unless the candidate edited it;
the judge reads it once. One passage failing leaves the text as it was.

A new text that passed its checks goes to Asked.ready before it is judged or stored, with no
session held: a letter the page takes as a file is rendered there (Refill), or refused.
"""

import hashlib
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Protocol

from pydantic import BaseModel
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner, AgentSpec
from applai.models import Application, DraftAnswer, Offer
from applai.orchestrator import ApplicationState
from applai.profile import Profile
from applai.texts import drafting as d
from applai.texts.draft.agent import drafting_spec, prompt_edits, prompt_writing_rules
from applai.texts.draft.answer import (
    ADJUSTED_LETTER_WORDS,
    COVER_LETTER,
    AnswerStatus,
    rendered,
    sentence_text,
)
from applai.texts.draft.checks import (
    DraftingError,
    _check_citations,
    _check_length,
    _check_structure,
    _run_id,
)
from applai.texts.draft.company import prompt_company_facts
from applai.texts.draft.judge import judge_answers
from applai.texts.draft.opening import flag_opening, prompt_openings

PASSAGE_PROMPT = """
passage, with rejected: the candidate asks for that passage of rejected's text alone to be
written again, following the remarks; the text is the whole one, for context, and the rest of
it stays as it is. Under the field's number, answer the new passage alone as a list of
sentences, about as long as the passage, in the text's language and tone, fitting what comes
before and after it: no other part of the text, no greeting and no sign-off. The length rules
of a question do not hold for it.
"""

type OnReplace = Callable[[Session, Application, DraftAnswer, str], None]


class FileNotReady(DraftingError):
    """A new text whose file the page cannot get: over one page, not rendered or not written."""


class Refill(Protocol):
    """Hands the page a new text (applai.apply.code_refill): ready makes its file, if it takes one,
    with no session held; then the call, in the transaction that stores the text over before."""

    def ready(self, answer_id: int, text: str) -> None: ...

    def __call__(
        self, session: Session, app: Application, answer: DraftAnswer, before: str
    ) -> None: ...


@dataclass(frozen=True)
class Asked:
    """What a rewrite asks of one text: its remarks, each a passage and what is wrong, and its
    instruction; only_passage, for its remarks' passages alone (RewriteRequest); and what makes
    its new text ready for the page (Refill.ready)."""

    answer_id: int
    remarks: list[dict[str, str]]
    instruction: str | None
    only_passage: bool
    ready: Callable[[int, str], None]


def rewrite_key(request: BaseModel) -> str:
    """The key of a rewrite's request, which says the same rewrite is posted again."""
    body = json.dumps(request.model_dump(), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(body.encode()).hexdigest()


def redraft(
    runner: AgentRunner, database: Engine, asked: Asked, profile: Profile, on_replace: OnReplace
) -> None:
    """Draft one text of a rewrite again: its remarks' passages alone (redraft_passage), else the
    whole text (applai.texts.drafting.redraft_answer). on_replace runs in the transaction that
    replaces it. Raises AgentError and DraftingError: the text then keeps its previous version."""
    if asked.only_passage:
        redraft_passage(runner, database, asked, profile, on_replace)
        return
    d.redraft_answer(
        runner,
        database,
        asked.answer_id,
        "",
        profile,
        remarks=asked.remarks or None,
        instruction=asked.instruction,
        require_rejected=False,
        before_replace=asked.ready,
        on_replace=on_replace,
    )


class Ticked(Protocol):
    """A remark's passage, and whether it alone is written again (gate.rewrite.Remark)."""

    passage: str
    only_passage: bool


def passage_problem(text: str, remarks: Sequence[Ticked]) -> str | None:
    """Why the remarks on a text cannot be drafted: a passage missing from it, or two passages
    written again alone that overlap, each where it first appears; None when they can."""
    if any(r.passage not in text for r in remarks):
        return "Passage not found"
    alone = [r.passage for r in remarks if r.only_passage]
    spans = sorted((text.find(p), text.find(p) + len(p)) for p in alone)
    return "Passages overlap" if any(b[0] < a[1] for a, b in pairwise(spans)) else None


def redraft_passage(
    runner: AgentRunner, database: Engine, asked: Asked, profile: Profile, on_replace: OnReplace
) -> None:
    """Draft the passage of each of a text's remarks again, one run each given the whole text,
    and put them in their places, the answer pending (this module's docstring), once every
    passage has its new words. No session is held open while the agents run: the answer is
    replaced only if it was not changed meanwhile. DraftingError names a passage that failed."""
    aid = asked.answer_id
    with Session(database) as session:
        answer = session.get_one(DraftAnswer, aid)
        application = session.get_one(Application, answer.application_id)
        offer = session.get_one(Offer, application.offer_id)
        sent = {"title": offer.title, "company": offer.company, "description": offer.description}
        fields, index, kind = application.form_fields or [], answer.field_index, answer.kind
        before, old = (answer.text, answer.edited_text, answer.status), answer.sentences
        shown = answer.edited_text or answer.text
        rules, edits, opens = (
            prompt_writing_rules(session, application.user_id),
            prompt_edits(session, application.user_id),
            (  # what a letter's opening is written from
                prompt_openings(session, application.id, kind == COVER_LETTER),
                prompt_company_facts(session, application.id, kind == COVER_LETTER),
            ),
        )
        lang, ids = application.copilot_language, (offer.id, application.id)
    # each passage's start, text, new sentences and new words
    run_id, replaced = 0, list[tuple[int, str, list[dict[str, Any]], str]]()
    if any(r["passage"] not in shown for r in asked.remarks):  # edited since the remarks
        why = f"Answer {aid} was changed while it was drafted again."
        raise DraftingError(why, "refused_changed")
    for n, remark in enumerate(asked.remarks, 1):
        passage = remark["passage"]
        rejected = {"field": index, "text": shown, "remarks": [remark], "passage": passage}
        if asked.instruction:
            rejected["instruction"] = asked.instruction
        spec = drafting_spec(
            sent, fields, [index], None, profile, rejected, None, rules, edits, lang, None, *opens
        )
        spec = _passage_spec(spec, fields[index], shown, passage, len(asked.remarks))
        try:
            result = runner.run_agent(
                spec, database=database, offer_id=ids[0], application_id=ids[1]
            )
        except AgentError as error:
            raise DraftingError(f"Answer {aid}'s passage {n}: {error}") from error
        run_id = _run_id(result.run_id)
        new, missing = d._sentences_or_missing(result.output["answers"][str(index)])
        if missing is not None:
            why = f"Drafting found no fact to write answer {aid}'s passage {n}."
            raise DraftingError(why, "refused_no_fact")
        _check_citations(database, run_id, [(kind, new)], profile)
        lead, tail = (
            passage[: len(passage) - len(passage.lstrip())],
            passage[len(passage.rstrip()) :],
        )
        replaced.append((shown.find(passage), passage, new, lead + rendered(new) + tail))
    text, sentences = _placed(shown, old, replaced)
    _check_length(database, run_id, kind, fields[index], text)
    if kind == COVER_LETTER and before[1] is None:  # the letter drafted, not the candidate's
        _check_structure(database, run_id, fields[index], sentences, ADJUSTED_LETTER_WORDS)
    asked.ready(aid, text)
    judged = DraftAnswer(sentences=sentences, kind=kind, field_index=index)
    judge_answers(runner, database, *ids, [judged], profile, fields, sent["company"] or "")
    with Session(database, expire_on_commit=False) as session, session.begin():
        answer = session.get_one(DraftAnswer, aid)
        application = session.get_one(Application, answer.application_id)
        now = answer.text, answer.edited_text, answer.status
        if now != before or not d.drafts_open(application, copilot=True):
            why = f"Answer {aid} was changed while it was drafted again."
            raise DraftingError(why, d.changed_code(application, copilot=True))
        answer.agent_run_id, answer.sentences, answer.text = run_id, sentences, text
        answer.status, answer.edited_text, answer.base_answer = AnswerStatus.PENDING, None, None
        answer.judge_issues = judged.judge_issues
        on_replace(session, application, answer, shown)
        flag_opening(session, answer, profile)  # it writes: after on_replace, which may lock


def _passage_spec(
    spec: AgentSpec, field: dict[str, Any], text: str, passage: str, passages: int
) -> AgentSpec:
    """Drafting's spec for the text, asking for one of its passages alone; in a field with a
    max_chars, given its length and its share of the characters the text leaves, not them all."""
    update = {"system_prompt": spec.system_prompt + PASSAGE_PROMPT}
    if limit := field.get("max_chars"):
        sent, free = json.loads(spec.input), (limit - len(text)) // passages
        sent["questions"][0]["max_chars"] = max(len(passage.strip()) + free, 1)
        update["input"] = json.dumps(sent, ensure_ascii=False, indent=2)
    return spec.model_copy(update=update)


def kept_error(application: Application) -> str | None:
    """The draft_error a rewrite leaves: kept while a copilot application not yet drafted had
    its Drafting fail (the page waits on it), else cleared."""
    early = application.state in (ApplicationState.CREATED, ApplicationState.FORM_CAPTURED)
    return application.draft_error if early and application.by_hand_at is None else None


def _placed(
    text: str,
    sentences: list[dict[str, Any]],
    replaced: list[tuple[int, str, list[dict[str, Any]], str]],
) -> tuple[str, list[dict[str, Any]]]:
    """The text and sentences with each passage's new words in place, the last passage first so
    the places of the earlier ones hold; each passage finds the sentences it holds among the
    text's own, so a sentence just written is never taken for old."""
    becomes: dict[int, list[dict[str, Any]]] = {}  # a sentence of the text: what it becomes
    for at, passage, new, words in sorted(replaced, key=lambda r: r[0], reverse=True):
        becomes |= _merged(sentences, becomes, passage, new, words)
        text = text[:at] + words + text[at + len(passage) :]
    return text, [s for i, old in enumerate(sentences) for s in becomes.get(i, [old])]


def _merged(
    old: list[dict[str, Any]],
    becomes: dict[int, list[dict[str, Any]]],
    passage: str,
    new: list[dict[str, Any]],
    words: str,
) -> dict[int, list[dict[str, Any]]]:
    """What the text's sentences the passage holds whole become: the first new, in its place
    and, in a letter, its paragraph, the others nothing; a passage inside one sentence gives
    that sentence (as becomes left it) the new words there, and their facts."""
    held = [i for i, sentence in enumerate(old) if sentence_text(sentence["text"]) in passage]
    if not held:  # inside one sentence: that sentence takes the new words, and their facts
        inside = [i for i, x in enumerate(old) if passage in sentence_text(x["text"])]
        if not inside:
            raise DraftingError("The passage is in no sentence of the answer.")
        sentence = becomes.get(inside[0], [old[inside[0]]])[0]
        changed = sentence_text(sentence["text"]).replace(passage, words, 1)
        facts = [*sentence.get("facts", []), *(f for n in new for f in n.get("facts", []))]
        return {inside[0]: [sentence | {"text": changed, "facts": list(dict.fromkeys(facts))}]}
    if "paragraph" in old[held[0]]:
        new = [sentence | {"paragraph": old[held[0]]["paragraph"]} for sentence in new]
    return {i: new if i == held[0] else [] for i in held}
