"""A drafted answer: its kinds and statuses, its text, and the limits that text is held to.

A short field (type text or number) is asked for its value alone; a message (a textarea labeled
message) for a note to the company; any other open question for about 150 words, refused over
200, or over a lower limit in words its label states, as one over its field's max_chars is
(length_problem). The cover letter's body comes in 4 paragraphs of cited sentences (Vous, Moi,
Parcours, Nous), or 3 with no Parcours to tell, 250 to 300 words, 10 % under at most and never
over, or is refused the same way (letter_problem); a box whose max_chars is too short for that
takes any shorter one (letter_floor). A very formal company's letter gets the
formal closing, which the candidate may switch in Review (applai.texts.correct.set_formal)
without drafting it again; a redraft keeps it. Code adds its greeting and sign-off, and a
message's, which cite no fact, in the offer's language, or the one the candidate chose in the
extension (copilot); Drafting is told the room they leave in the box (body_room). Code
(applai.texts.draft.checks) refuses a run that misses a limit: nothing here reads or writes the
database.
"""

import re
from enum import StrEnum
from typing import Any

from applai.profile import Profile
from applai.text import fold
from applai.texts.cv import offer_language
from applai.texts.draft.base import SHORT, question_of
from applai.texts.draft.fields import is_message

QUESTION, COVER_LETTER = "question", "cover_letter"  # draft_answers.kind
ANSWER_WORDS = 200  # the most words of an open answer neither short nor a message; 150 asked
LETTER_PARAGRAPHS = (3, 4)  # from and to, in a letter's body, short or not: 4 are asked
LETTER_WORDS = (250, 300)  # from and to, in the letter's body
SHORT_LETTER_WORDS = (150, 200)  # likewise, in a short cover letter's body
# Likewise, once a passage alone is written again: the letter may be short, or older than its range.
ADJUSTED_LETTER_WORDS = (SHORT_LETTER_WORDS[0], LETTER_WORDS[1])
# A letter this much shorter or longer than its range still passes, never one over LETTER_WORDS.
WORDS_MARGIN = 0.1
# The characters a letter's box needs per word of its body, its greeting and sign-off counted in.
_ROOM_PER_WORD = 10
# The greeting and the sign-off code adds to a letter, in the offer's language.
_LETTER_ENDS = {"fr": ("Madame, Monsieur,", "Cordialement,"),
                "en": ("Dear Hiring Team,", "Kind regards,")}  # fmt: skip
# What closes a letter whose company is very formal (a bank, an administration, a large group).
_FORMAL_CLOSINGS = {"fr": "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées.",
                    "en": "Yours faithfully,"}  # fmt: skip
# The greeting and the closing line code adds to a message (is_message), likewise.
_MESSAGE_ENDS = {"fr": ("Bonjour,", "Cordialement,"), "en": ("Hello,", "Kind regards,")}


class AnswerStatus(StrEnum):
    """draft_answers.status: pending until the candidate's label (applai.texts.correct); missing
    when no fact answers the question, until the candidate writes its text (edited); cleared
    when its optional field asks what the facts do not say (Drafting stores it so) or the
    candidate emptied it (applai.texts.correct): Filling leaves
    the field blank."""

    PENDING = "pending"
    ACCEPTED = "accepted"
    EDITED = "edited"
    REJECTED = "rejected"
    MISSING = "missing"
    CLEARED = "cleared"


# A number of words in a folded clause of a label (« 250 words max », « 1 100 mots »): a part
# number before it (« question 2 100 words ») is not its thousands.
_WORDS_LIMIT = re.compile(
    r"(?:\b(?:question|q|part|partie|section|step|etape) \d+ )?"
    r"\b(?P<n>\d{1,3}(?: \d{3})+|\d+) (?:words?|mots?)\b"
)
# A word that negates the bound it comes right before (« no more than », « pas moins de »).
_NEGATION = r"(?:no|not|never|without|cannot|pas|non|jamais|sans)"
# A bound on a number of words, in a folded clause: a maximum or a minimum, which a negation
# right before it turns into the other.
_BOUND = (
    rf"(?P<bound>(?P<neg>{_NEGATION} )?(?:"
    r"(?P<max>maximum of|maximum|max|at most|au plus|up to|jusqu a|less than|fewer than"
    r"|moins de|or less|or fewer|ou moins|limit of|limited to|limit|limite de|limite a|limite"
    r"|under|below|within)"
    r"|(?P<min>minimum of|minimum|min|at least|au moins|more than|plus de|or more|ou plus"
    r"|over|above)))"
)
_BOUND_BEFORE = re.compile(rf"\b{_BOUND} $")  # right before a number
_BOUND_AFTER = re.compile(rf" {_BOUND}\b")  # right after it, matched where it ends
_BOUNDS = re.compile(rf"\b{_BOUND}\b")  # every bound of a clause
# Every negation of a clause; fold reads « don't » as « don t ».
_NEGATIONS = re.compile(rf"\b(?:{_NEGATION}|\w+n t)\b")
# Where a clause of a label ends: fold drops this punctuation, so a label is cut there first.
# A bracket, a colon or the dot of « Min. » can sit between a bound and its number: no cut.
_CLAUSE_END = re.compile(r"[,;\n]|(?<!\bmin)(?<!\bmax)[.!?](?=\s|$)", re.IGNORECASE)
_THOUSANDS = re.compile(r"(?<=\d)[,.](?=\d{3}\b)")  # « 1,000 » reads 1000
# Facts' ids and company facts'. « C1 » and « C2 » are also levels of English (« anglais #F1, C1
# certifié »): without a # they are ids only in a bracket of ids alone, or in a list that goes on
# with C3, the last id a company fact has and no level (« #C1, C2, C3 »). In doubt they stay.
_CITED_IDS = re.compile(
    r"\s*[(\[]#[FC]\d+(?:[,;\s]+#?[FC]\d+)*[)\]]"
    r"|\s*[(\[]?#[FC]\d+(?:[,;\s]+(?:#?F\d+|#C\d+|(?:C[12][,;\s]+)*C3(?!\w|\.\w)))*[)\]]?"
)


def letter_problem(
    letter: list[dict[str, Any]],
    words: tuple[int, int] = LETTER_WORDS,
    fewest: int = LETTER_PARAGRAPHS[0],
) -> str | None:
    """Why a letter's body (paragraphed) misses its structure, or None: from fewest
    paragraphs to the most of LETTER_PARAGRAPHS, of words words in all, from and to."""
    most = LETTER_PARAGRAPHS[1]
    if not fewest <= (paragraphs := len({s.get("paragraph", 0) for s in letter})) <= most:
        return f"the cover letter has {paragraphs} paragraphs, not {fewest} to {most}"
    low, high = words
    if not low <= (count := len(rendered(letter).split())) <= high:
        return f"the cover letter has {count} words, not {low} to {high}"
    return None


def letter_floor(field: dict[str, Any], low: int) -> tuple[int, int]:
    """The fewest words and paragraphs of a letter's body in its field: low and those of
    LETTER_PARAGRAPHS, or one of each when its max_chars has no room for a full letter
    (LETTER_WORDS), whatever low is: a letter drafted there at any length is then written again,
    shortened or changed by a passage at any length too, within the characters told (body_room)."""
    limit = field.get("max_chars")
    if limit and limit < LETTER_WORDS[0] * (1 - WORDS_MARGIN) * _ROOM_PER_WORD:
        return 1, 1
    return low, LETTER_PARAGRAPHS[0]


def words_limit(kind: str, field: dict[str, Any]) -> int | None:
    """The most words of an open answer neither short nor a message: ANSWER_WORDS, or a lower
    limit its label states. None for a short field, a message and the letter: their own
    rules hold."""
    if kind == COVER_LETTER or field["type"] in SHORT or is_message(field):
        return None
    clauses = _CLAUSE_END.split(_THOUSANDS.sub("", question_of(field)))
    stated = [n for clause in map(fold, clauses) for n in _maximums(clause)]
    return min([ANSWER_WORDS, *(n for n in stated if n > 0)])


def _maximums(clause: str) -> list[int]:
    """The numbers of words a folded clause of a label states as a maximum. A number takes the
    bound right before it, unless the number before took that one as its bound after
    (« 50 words min 100 words max »); else the bound right after it. A number with a minimum,
    or with no bound this reads, is no limit, and neither is any number of a clause with more
    bounds than numbers (« minimum word limit: 100 words ») or a negation apart from its bound
    (« not be under 100 words »): refusing an answer the label asks for blocks its
    application, while a limit this misses leaves ANSWER_WORDS."""
    numbers = list(_WORDS_LIMIT.finditer(clause))
    bounds = list(_BOUNDS.finditer(clause))
    negated = sum(1 for bound in bounds if bound["neg"])
    if len(bounds) > len(numbers) or len(_NEGATIONS.findall(clause)) > negated:
        return []
    maximums: list[int] = []
    taken = -1
    for m in numbers:
        bound = _BOUND_BEFORE.search(clause, 0, m.start("n"))
        if not bound or bound.start("bound") == taken:
            bound = _BOUND_AFTER.match(clause, m.end())
            taken = bound.start("bound") if bound else -1
        if bound and bool(bound["max"]) != bool(bound["neg"]):
            maximums.append(int(m["n"].replace(" ", "")))
    return maximums


def length_problem(kind: str, field: dict[str, Any], text: str) -> str | None:
    """Why an answer's text is too long, or None: over its field's max_chars, when it has one,
    or over its words_limit."""
    if (limit := field.get("max_chars")) and len(text) > limit:
        return f"the answer has {len(text)} characters, more than {limit}"
    if (most := words_limit(kind, field)) and (count := len(text.split())) > most:
        return f"the answer has {count} words, more than {most}"
    return None


def paragraphed(paragraphs: list[list[dict[str, Any]]]) -> list[dict[str, Any]]:
    """A letter's paragraphs as one list of sentences, each with its paragraph's index."""
    return [{**s, "paragraph": index} for index, sentences in enumerate(paragraphs)
            for s in sentences]  # fmt: skip


def sentence_text(text: str) -> str:
    """A drafted sentence without the facts' ids the agent may have written in it."""
    return _CITED_IDS.sub("", text)


def rendered(sentences: list[dict[str, Any]]) -> str:
    """An answer's text, without the facts' ids: its sentences joined with a space, and a
    letter's paragraphs with a blank line. An answer is one paragraph."""
    paragraphs: dict[int, list[str]] = {}
    for sentence in sentences:
        paragraphs.setdefault(sentence.get("paragraph", 0), []).append(
            sentence_text(sentence["text"])
        )
    return "\n\n".join(" ".join(paragraph) for paragraph in paragraphs.values())


def letter_closing(language: str, formal: bool) -> str:
    """The line that closes a letter in language: the formal closing, else the usual one."""
    return _FORMAL_CLOSINGS[language] if formal else _LETTER_ENDS[language][1]


def greeting_language(letter: str) -> str | None:
    """The language a letter was drafted in, by the greeting code gave it; none for another text."""
    return next((lang for lang, ends in _LETTER_ENDS.items() if letter.startswith(ends[0])), None)


def answer_text(  # noqa: PLR0913 - each argument a part of the text, as its callers hold them
    kind: str,
    field: dict[str, Any],
    sentences: list[dict[str, Any]],
    offer: dict[str, str | None],
    profile: Profile,
    chosen: str | None = None,
    formal: bool = False,
) -> str:
    """An answer's text; a letter's or a message's body between its greeting and its sign-off,
    in the language chosen, else the offer's, signed with the candidate's name; a formal
    letter's sign-off is the formal closing. Neither states a fact: neither cites one (ADR 0008).
    A box they would take over half of gets the body alone."""
    if kind != COVER_LETTER and not is_message(field):
        return rendered(sentences)
    longest = "".join(_ends(kind, offer, profile, chosen, formal=True))  # whether formal or not
    if (limit := field.get("max_chars")) and 2 * len(longest) > limit:
        return rendered(sentences)
    before, after = _ends(kind, offer, profile, chosen, formal)
    return f"{before}{rendered(sentences)}{after}"


def body_room(
    kind: str,
    field: dict[str, Any],
    offer: dict[str, str | None],
    profile: Profile,
    chosen: str | None = None,
) -> int | None:
    """The most characters of an answer's sentences in its field, or None when it has no
    max_chars: what answer_text adds to them is off, a letter's formal closing counted."""
    if not (limit := field.get("max_chars")):
        return None
    return limit - len(answer_text(kind, field, [], offer, profile, chosen, formal=True))


def _ends(
    kind: str, offer: dict[str, str | None], profile: Profile, chosen: str | None, formal: bool
) -> tuple[str, str]:
    """What answer_text puts before and after a letter's or a message's body."""
    language = offer_language(offer["title"] or "", offer["description"], ("fr", "en"), chosen)
    greeting, sign_off = (_LETTER_ENDS if kind == COVER_LETTER else _MESSAGE_ENDS)[language]
    if kind == COVER_LETTER:
        sign_off = letter_closing(language, formal)
    name = f"{profile.identity.first_name} {profile.identity.last_name}"
    return f"{greeting}\n\n", f"\n\n{sign_off}\n{name}"
