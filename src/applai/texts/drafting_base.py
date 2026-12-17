"""Drafting: the questions code answers with the profile's base answer, not the agent."""

import re

from applai.profile import Profile
from applai.text import fold

# A question code answers with the base answer of this name, word for word, when the profile
# has it: its patterns in French and in English, on folded labels. A current salary is none.
BASE_QUESTIONS = {
    "salary_expectation": {
        "fr": re.compile(
            r"\b(pretentions? salariales?|salaire (souhaite|attendu|vise|demande)"
            r"|remuneration (souhaitee|attendue|demandee))\b"
        ),
        "en": re.compile(
            r"\b(salary expectations?|expected salary|desired salary|salary requirements?)\b"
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
}


def asks(name: str, label: str) -> bool:
    """Whether a question's label asks for the base answer of this name, in either language."""
    return any(pattern.search(fold(label)) for pattern in BASE_QUESTIONS[name].values())


def base_answer(label: str, profile: Profile, chosen: str | None) -> tuple[str, str] | None:
    """The name and the text of the base answer a question's label asks for (BASE_QUESTIONS),
    in the language chosen, else the label's; none when the profile has no such base answer."""
    folded = fold(label)
    for name, patterns in BASE_QUESTIONS.items():
        asked = [lang for lang, pattern in patterns.items() if pattern.search(folded)]
        if asked and (answer := profile.base_answers.get(name)):
            return name, answer.en if (chosen or asked[0]) == "en" else answer.fr
    return None
