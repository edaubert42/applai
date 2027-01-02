"""What code checks of a CV tailoring run before any of it is kept (applai.texts.cv_tailoring).

A new text cites facts it may use (ADR 0008) and holds no capitalized word nor number found neither
in the CV nor in them; an intro holds its length, a change names what the CV has. A refusal's
reason quotes nothing of the CV nor of the text: the words an intro is refused for are kept apart
(Tailored.refused_words), for the second run that is asked for a right one.
"""

import json
import re
from dataclasses import dataclass, field
from typing import Any

from applai.headline import headline_problem
from applai.models import CvChange
from applai.profile import Diffusion, Fact, FactStatus, Profile
from applai.texts.pdf.cv_source import CvError, bullet, contract_intro, listed

INVENTED = "holds a capitalized word or a number found neither in the CV nor in its facts"
BULLET_OPS = ["reword", "drop"]  # only when the candidate turns cv_reword_bullets on
INTRO_PATH = "summary"  # an intro change's path
INTRO_GROWTH = 1.2  # an adapted intro is at most the contract's intro this many times as long


@dataclass
class Tailored:
    """What a run kept: the headline (none: the source's), the photo, the changes; refused_words,
    those the intro was refused for, none once it is right."""

    headline: str | None
    photo: str
    photo_reason: str
    changes: list[CvChange] = field(default_factory=list[CvChange])
    refused_words: list[str] = field(default_factory=list[str], repr=False)


_TOKEN = re.compile(r"\w+")
# The space after a sentence's end mark, or a line break that follows no , : ;
_SENTENCE_BREAK = re.compile(r"(?<=[.!?…])\s+|(?<![,:;\s])\s*\n")


def _citation_problem(cited: list[str], facts: dict[str, Fact]) -> str | None:
    if not cited:
        return "cites no fact"
    for fact_id in cited:
        fact = facts.get(fact_id)
        if fact is None:
            return f"cites #{fact_id}, which is not in the profile"
        if fact.status != FactStatus.VALIDATED:
            return f"cites #{fact_id}, which is {fact.status}"
        if fact.diffusion == Diffusion.NEVER:
            return f"cites #{fact_id}, whose diffusion is never"
    return None


def _invented(text: str, cited: list[str], facts: dict[str, Fact], known: set[str]) -> list[str]:
    """The capitalized words and the numbers of text that known and the cited facts lack.

    The first word of a sentence may be known in lowercase only: a common word.
    """
    known = known | set(_TOKEN.findall(" ".join(facts[fact_id].text for fact_id in cited)))
    words: list[str] = []
    for sentence in _SENTENCE_BREAK.split(text):
        for index, token in enumerate(_TOKEN.findall(sentence)):
            number = any(char.isdigit() for char in token)
            sentence_start = not number and not index and token.lower() in known
            if (number or token[0].isupper()) and token not in known and not sentence_start:
                words.append(token)
    return list(dict.fromkeys(words))


def _text_problem(
    text: str, cited: list[str], facts: dict[str, Fact], known: set[str]
) -> str | None:
    """Why a new text citing facts is refused, or None: a reword's or an intro's."""
    if not text:
        return "the new text is empty"
    if problem := _citation_problem(cited, facts):
        return problem
    return INVENTED if _invented(text, cited, facts, known) else None


def _checked(
    change: dict[str, Any], data: dict[str, Any], facts: dict[str, Fact], known: set[str],
    reword_bullets: bool,
) -> CvChange | str:  # fmt: skip
    """The change to keep, or why it is refused. The reason quotes nothing of the CV."""
    op, path = change["op"], change["path"]
    if op in BULLET_OPS and not reword_bullets:
        return "rewording and dropping bullets is off"
    try:
        items, old = (listed(data, path), None) if op == "reorder" else (None, bullet(data, path))
    except CvError:
        return "not a path in the CV"
    if op == "reorder":
        if items is None:
            return "not a list of bullets nor skills"
        order: list[int] = change["order"] or []
        if sorted(order) != list(range(len(items))):
            return "the order is not a permutation of the list"
        new = json.dumps([items[i] for i in order], ensure_ascii=False)
        return CvChange(op=op, path=path, old_text=json.dumps(items, ensure_ascii=False),
                        new_text=new, facts=[])  # fmt: skip
    if old is None:
        return "not a bullet of the CV"
    if op == "drop":
        return CvChange(op=op, path=path, old_text=old, new_text=None, facts=[])
    text, cited = (change["text"] or "").strip(), change["facts"]
    if problem := _text_problem(text, cited, facts, known):
        return problem
    return CvChange(op=op, path=path, old_text=old, new_text=text, facts=cited)


def intro_checked(
    output: dict[str, Any], old: str, facts: dict[str, Fact], known: set[str]
) -> CvChange | str | None:
    """The intro to keep in place of the contract's (old), why it is refused, or None."""
    text, cited = (output["intro"] or "").strip(), output["intro_facts"]
    if output["intro"] is None or text == old.strip():
        return None
    if problem := _text_problem(text, cited, facts, known):
        return problem
    if len(text) > INTRO_GROWTH * len(old.strip()):
        return "longer than the contract's intro plus 20 %"
    if "\N{EM DASH}" in text or "\N{EN DASH}" in text:  # the CV's checks refuse them
        return "holds an em or en dash"
    return CvChange(op="intro", path=INTRO_PATH, old_text=old, new_text=text, facts=cited)


def checked_against(data: dict[str, Any], profile: Profile) -> tuple[dict[str, Fact], set[str]]:
    """What a new text is checked against: the profile's facts by id, the words of the CV."""
    known = set(_TOKEN.findall(json.dumps(data, ensure_ascii=False)))
    return {fact.id: fact for fact in profile.facts}, known


def checked(
    output: dict[str, Any],
    data: dict[str, Any],
    profile: Profile,
    offer: tuple[str, str],
    reword_bullets: bool,
) -> tuple[Tailored, list[str]]:
    """What code keeps of the agent's output on the offer (its company and contract), and why it
    refused the rest. The intro is the one data has for contract."""
    company, contract = offer
    refusals: list[str] = []
    headline: str | None = output["headline"].strip()
    if problem := headline_problem(headline or "", company):
        refusals.append(f"headline: {problem}")
        headline = None
    tailored = Tailored(headline, output["photo"], output["photo_reason"])
    facts, known = checked_against(data, profile)
    intro = intro_checked(output, contract_intro(data, contract), facts, known)
    if isinstance(intro, str):
        refusals.append(f"intro: {intro}")
        if intro == INVENTED:
            tailored.refused_words = _invented(output["intro"], output["intro_facts"], facts, known)
    elif intro is not None:
        tailored.changes.append(intro)
    for number, change in enumerate(output["changes"], 1):
        kept = _checked(change, data, facts, known, reword_bullets)
        if isinstance(kept, CvChange) and any(c.path == kept.path for c in tailored.changes):
            kept = "changes what an earlier change does"
        if isinstance(kept, str):
            refusals.append(f"change {number}: {kept}")
        else:
            tailored.changes.append(kept)
    return tailored, refusals
