"""Drafting: the words a field asks, the questions code answers with the profile's base answer,
not the agent, and what Drafting is told of a candidate's instruction on a question."""

import re
from typing import Any

from applai.profile import Profile
from applai.text import fold

# Up to three words between two words of a pattern: « salaire annuel brut souhaité ».
_WORDS = r"(\w+ ){0,3}"
# A question code answers with the base answer of this name, word for word, when the profile
# has it: its patterns in French and in English, on folded labels. A current salary is none,
# nor a question asking why (« Why do you want to leave your current company? »). A French
# pattern matches no English label: the first language matched picks the answer's.
BASE_QUESTIONS = {
    "salary_expectation": {
        "fr": re.compile(
            rf"\b(pretentions? salariales?|salaire {_WORDS}(souhaite|attendu|vise|demande)"
            rf"|remuneration {_WORDS}(souhaitee|attendue|demandee))\b"
        ),
        "en": re.compile(
            rf"\b(salary expectations?|expected {_WORDS}salary|desired salary"
            r"|salary requirements?)\b"
        ),
    },
    "availability": {
        "fr": re.compile(
            r"\b(disponibilites?|preavis|date de (debut|demarrage|prise de poste)"
            r"|a partir de quand|disponible a partir de"
            r"|quand pouvez vous (commencer|demarrer))\b"
        ),
        "en": re.compile(
            r"\b(start date|notice period|availability|when can you start"
            r"|available (to start|from)|earliest start)\b"
        ),
    },
    "location": {
        "fr": re.compile(
            r"\b(ou (etes vous|es tu) (actuellement )?(base|situe|domicilie)e?"
            r"|ou habitez vous|(lieu|ville|pays) de residence)\b"
            r"|^(quelle est )?(votre )?localisation actuelle$"
        ),
        "en": re.compile(
            r"\b(where are you (currently )?(located|based)|where do you (currently )?live"
            r"|(city|country|place) of residence)\b|^(what is )?(your )?current location$"
        ),
    },
    "work_authorization": {
        "fr": re.compile(
            r"\b(permis de travail|autorisation de travail|autorisee? a travailler"
            r"|besoin d un visa)\b"  # not parrainage: a referral as often as a visa sponsor
        ),
        "en": re.compile(
            r"\b(visa sponsorship|sponsorship|work permit|work authori[sz]ation"
            r"|(authori[sz]ed|eligible|permitted) to work|right to work)\b"
        ),
    },
    "current_company": {  # a position or a company: the base answer reads as both
        "fr": re.compile(
            r"^(quelle? est )?(votre )?(poste|entreprise|employeur|societe) actuel(le)?$"
        ),
        "en": re.compile(
            r"^(what is )?(your )?(current|present) (company|employer|position|job title)$"
        ),
    },
}


SALARY = "salary_expectation"
SHORT = ("text", "number")  # the types of a short field: its answer is a value alone


def asks(name: str, label: str) -> bool:
    """Whether a question's label asks for the base answer of this name, in either language."""
    return any(pattern.search(fold(label)) for pattern in BASE_QUESTIONS[name].values())


def asks_figure(field: dict[str, Any]) -> bool:
    """Whether a field taking only a number asks the salary expected, outside an add-another
    section: Filling gives it a figure (applai.form.code_fields), Drafting no answer."""
    return field["type"] == "number" and not field.get("section") and asks(SALARY, field["label"])


def drafted_short(field: dict[str, Any]) -> bool:
    """Whether Drafting asks a field's value alone: a text or number field, but a number field
    asking the salary (asks_figure)."""
    return field["type"] in SHORT and not asks_figure(field)


def question_of(field: dict[str, Any]) -> str:
    """The words a field asks: the question the candidate gave for its box, if any
    (applai.apply.copilot_question), else its label."""
    return field.get("question") or field["label"]


# Added only when the candidate gives an instruction with a question they point at on copilot
# (applai.apply.copilot_question): without it Drafting's prompt is the bench's.
INSTRUCTION_PROMPT = """
instruction, when a question has it: what the candidate asks of that answer. Follow it, but it
never allows a sentence without a valid fact from the fact list.
"""


def base_answer(label: str, profile: Profile, chosen: str | None) -> tuple[str, str] | None:
    """The name and the text of the base answer a question's label asks for (BASE_QUESTIONS),
    in the language chosen, else the label's; none when the profile has no such base answer."""
    folded = fold(label)
    for name, patterns in BASE_QUESTIONS.items():
        asked = [lang for lang, pattern in patterns.items() if pattern.search(folded)]
        if asked and (answer := profile.base_answers.get(name)):
            return name, answer.en if (chosen or asked[0]) == "en" else answer.fr
    return None
