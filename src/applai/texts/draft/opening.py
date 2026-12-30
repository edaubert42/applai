"""How a cover letter opens: its first sentence, beside the candidate's other letters', and whether
its first paragraph cites one of the application's company facts.

Drafting is sent the first sentences of the last OPENINGS letters of the other applications
(prompt_openings), never to open like one of them. A letter that still opens like one of any
other application, or like the base letter, gets the issue OPENING_REUSED beside the judge's
(applai.texts.draft.judge). flag_opening adds it in the transaction that stores the letter, not
as the judge reads it: a letter another application's run stored meanwhile is seen. Two openings
are compared folded, each read by letter_sentences. The application's own letter, in an earlier
version or a variant, never counts. Likewise, a letter whose first paragraph cites no company fact
gets OPENING_WITHOUT_COMPANY_FACT, or OPENING_FROM_OFFER when the application has none.
"""

import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import Application, DraftAnswer
from applai.profile import Profile
from applai.text import fold
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.draft.company import company_facts

OPENING_REUSED = "opening_reused"
OPENING_WITHOUT_COMPANY_FACT = "opening_without_company_fact"
OPENING_FROM_OFFER = "opening_from_offer"  # the one issue fast apply passes (ADR 0012)
OPENING_ISSUES = (OPENING_REUSED, OPENING_WITHOUT_COMPANY_FACT, OPENING_FROM_OFFER)
OPENINGS = 10  # the most recent letters whose first sentence Drafting receives

# The greetings a letter starts with, each up to its comma or its line's end (« Madame, Monsieur, »,
# « Dear Ms. Martin, »): five words at most after the first, so a sentence that starts alike stays.
_GREETING = re.compile(
    r"\s*(?:(?:ch(?:er|ère)s?|madame|mesdames|monsieur|messieurs|bonjour|hello|hi|dear)(?![\w-])"
    r"(?:\.|(?:[^\S\n]+[^\s,:!]+){0,5}[^\S\n]*(?:[,:!]|(?<![.?…])\n))\s*)+",
    re.IGNORECASE,
)
_PARAGRAPH_END = re.compile(r"\n\s*\n")
# A space after a sentence's last mark, and its closing quote if any; none after an initial or a
# short title (« M. Martin »), nor before a word in lowercase (« Yahoo! est »).
_SENTENCE_END = re.compile(
    r"(?:(?<=[.!?…])|(?<=[.!?…][»”\"])|(?<=[.!?…]\s»))(?<!\b[A-Z]\.)(?<!\b(?:Mr|Ms|Dr|St)\.)(?<!\bM(?:me|rs)\.)"
    r"\s+(?![\sa-zà-ÿ»”])"
)


def letter_sentences(text: str) -> list[str]:
    """The sentences of a letter's text, its greeting left out, each on one line and with straight
    apostrophes: fold would read « m'attire » typed with a curly one as another word."""
    text = text.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'")
    greeting = _GREETING.match(text)
    body = text[greeting.end() :] if greeting else text
    parts = (s for p in _PARAGRAPH_END.split(body) for s in _SENTENCE_END.split(p))
    return [" ".join(part.split()) for part in parts if part.strip()]


def _other_openings(session: Session, application_id: int) -> list[str]:
    """The first sentence of each letter of the candidate's other applications, the edited text
    else the drafted one, newest first."""
    owner = select(Application.user_id).where(Application.id == application_id).scalar_subquery()
    query = (
        select(DraftAnswer.edited_text, DraftAnswer.text)
        .where(
            DraftAnswer.user_id == owner,
            DraftAnswer.kind == COVER_LETTER,
            DraftAnswer.application_id != application_id,
        )
        .order_by(DraftAnswer.id.desc())
    )
    letters = (letter_sentences(edited or text) for edited, text in session.execute(query))
    return [sentences[0] for sentences in letters if sentences]


def prompt_openings(session: Session, application_id: int, letter: bool = True) -> list[str]:
    """The openings Drafting's input receives for a letter of the application; none when the run
    writes no letter."""
    return _other_openings(session, application_id)[:OPENINGS] if letter else []


def flag_opening(session: Session, answer: DraftAnswer, profile: Profile) -> None:
    """Give a letter just drafted, or a variant just picked, the issues of its opening:
    OPENING_REUSED when it opens like another letter, then the one of a first paragraph that cites
    no company fact (_company_issue); and take off those that no longer hold. Nothing for another
    answer, nor for a letter the judge did not read: it stays not judged.

    The letter is written first: its write takes the database's lock, so of two applications'
    runs that store the same opening at once, the second reads the first's."""
    if answer.kind != COVER_LETTER or answer.judge_issues is None:
        return
    session.flush()
    base = profile.base_letters
    known = [s[0] for text in (base.fr, base.en) if text and (s := letter_sentences(text))]
    reused = {fold(s) for s in [*known, *_other_openings(session, answer.application_id)]} - {""}
    first = letter_sentences(answer.text)[:1]
    found = [OPENING_REUSED] if any(fold(s) in reused for s in first) else []
    found += _company_issue(session, answer)
    managed = [{"sentence": None, "reason": reason} for reason in OPENING_ISSUES]
    kept = [i for i in answer.judge_issues if i not in managed]
    answer.judge_issues = [*kept, *({"sentence": None, "reason": reason} for reason in found)]


def _company_issue(session: Session, answer: DraftAnswer) -> list[str]:
    """What is wrong when a letter's first paragraph cites none of its application's company facts:
    it had some, or none was stored. Nothing when it cites one."""
    company = company_facts(session, answer.application_id)
    if not company:
        return [OPENING_FROM_OFFER]
    opening = [s for s in answer.sentences if s.get("paragraph", 0) == 0]
    cites = any(fact in company for sentence in opening for fact in sentence["facts"])
    return [] if cites else [OPENING_WITHOUT_COMPANY_FACT]
