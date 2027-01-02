"""What code checks of a Drafting run before any of its answers is stored: check, one call.

Every sentence cites only facts it may use (ADR 0008), a cover letter's body has its structure,
and each text fits its limits (applai.texts.draft.answer). A run that misses one is refused: its
outcome says which, and DraftingError why. A passage written again alone
(applai.texts.adjust) takes the checks one by one: its text also holds sentences of an earlier
run, or the candidate's own.
"""

from collections.abc import Collection
from typing import Any, NoReturn

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.models import AgentRun
from applai.profile import Diffusion, FactStatus, Profile
from applai.texts.draft.answer import (
    COVER_LETTER,
    LETTER_WORDS,
    WORDS_MARGIN,
    length_problem,
    letter_floor,
    letter_problem,
)
from applai.texts.draft.company import company_facts
from applai.texts.draft.refusal import Refusal

INVALID_CITATION = "invalid_citation"  # the outcome of a run whose citations code refused
# The outcome of a run whose letter code refused for its structure; past runs have
# letter_too_long, when a letter was refused only over 300 words.
LETTER_STRUCTURE = "letter_structure"
ANSWER_TOO_LONG = "answer_too_long"  # likewise, an answer over its max_chars or words

# A drafted answer to check: its kind, its form's field, its sentences and its text.
type Drafted = tuple[str, dict[str, Any], list[dict[str, Any]], str]


class DraftingError(Refusal):
    """An application not drafted. The message names facts by id, never their text."""


def check(
    database: Engine,
    run_id: int | None,
    profile: Profile,
    answers: list[Drafted],
    words: tuple[int, int] = LETTER_WORDS,
) -> int:
    """The run's id, once its answers pass: every answer's citations, then the letter's
    structure, its body of words words, from and to, then each text's length. Else records the
    first problem's outcome on the run and raises DraftingError."""
    run_id = _run_id(run_id)
    cited = [(kind, sentences) for kind, _, sentences, _ in answers]
    _check_citations(database, run_id, cited, profile)
    for kind, field, sentences, _ in answers:
        if kind == COVER_LETTER:
            _check_structure(database, run_id, field, sentences, words)
    for kind, field, _, text in answers:
        _check_length(database, run_id, kind, field, text)
    return run_id


def citation_problem(
    sentences: list[dict[str, Any]], profile: Profile, company: Collection[str] | None = None
) -> str | None:
    """Why a sentence may not be written, or None: each cites only facts it may use. company holds
    the ids of the company facts a cover letter may cite; None for any other answer, which may
    cite none."""
    facts = {fact.id: fact for fact in profile.facts}
    for sentence in sentences:
        if not sentence["facts"]:
            return "a sentence cites no fact"
        for fact_id in sentence["facts"]:
            if fact_id.startswith("C"):  # a company fact's id: a candidate's fact has an F
                if company is None:
                    return f"a sentence outside the cover letter cites #{fact_id}, a company fact"
                if fact_id not in company:
                    return (
                        f"a sentence cites #{fact_id}, which is not a company fact of the"
                        " application"
                    )
                continue
            fact = facts.get(fact_id)
            if fact is None:
                return f"a sentence cites #{fact_id}, which is not in the profile"
            if fact.status != FactStatus.VALIDATED:
                return f"a sentence cites #{fact_id}, which is {fact.status}"
            if fact.diffusion == Diffusion.NEVER:
                return f"a sentence cites #{fact_id}, whose diffusion is never"
    return None


def _run_id(run_id: int | None) -> int:
    if run_id is None:  # run_agent records it, given the database
        raise DraftingError("Drafting: the agent run was not recorded.")
    return run_id


def _check_citations(
    database: Engine, run_id: int, answers: list[tuple[str, list[dict[str, Any]]]], profile: Profile
) -> None:
    """Refuse the run if a sentence of its answers, each with its kind, cites a fact it may not
    use (ADR 0008): of the company, only its application's, in its cover letter."""
    with Session(database) as session:
        application_id = session.get_one(AgentRun, run_id).application_id
        company = company_facts(session, application_id) if application_id is not None else {}
    for kind, sentences in answers:
        citable = company if kind == COVER_LETTER else None
        if problem := citation_problem(sentences, profile, citable):
            _refuse(database, run_id, INVALID_CITATION, problem)


def _check_structure(
    database: Engine,
    run_id: int,
    field: dict[str, Any],
    letter: list[dict[str, Any]],
    words: tuple[int, int],
) -> None:
    """Refuse the run if its letter's body misses its structure (letter_problem), its words
    given WORDS_MARGIN on each side but none over LETTER_WORDS, and fewer in a box too short
    for them (letter_floor); the bench keeps the range itself."""
    low, high = round(words[0] * (1 - WORDS_MARGIN)), round(words[1] * (1 + WORDS_MARGIN))
    low, fewest = letter_floor(field, low)
    if problem := letter_problem(letter, (low, min(high, LETTER_WORDS[1])), fewest):
        _refuse(database, run_id, LETTER_STRUCTURE, problem)


def _check_length(
    database: Engine, run_id: int, kind: str, field: dict[str, Any], text: str
) -> None:
    """Refuse the run if an answer's text is too long (length_problem)."""
    if problem := length_problem(kind, field, text):
        _refuse(database, run_id, ANSWER_TOO_LONG, problem)


def _refuse(database: Engine, run_id: int, outcome: str, problem: str) -> NoReturn:
    with Session(database) as session, session.begin():
        session.get_one(AgentRun, run_id).outcome = outcome
    raise DraftingError(f"Drafting refused: {problem}.")
