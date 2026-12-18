"""Drafting: the questions code answers with the profile's base answer, not the agent; and when
an application's texts may be drafted again."""

import re
from typing import Any

from applai.models import Application
from applai.orchestrator import ENDED_STATES, ApplicationState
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


SALARY = "salary_expectation"
SHORT = ("text", "number")  # the types of a short field: its answer is a value alone


def asks(name: str, label: str) -> bool:
    """Whether a question's label asks for the base answer of this name, in either language."""
    return any(pattern.search(fold(label)) for pattern in BASE_QUESTIONS[name].values())


def asks_figure(field: dict[str, Any]) -> bool:
    """Whether a field taking only a number asks the salary expected, outside an add-another
    section: Filling gives it a figure (applai.form.salary), Drafting no answer."""
    return field["type"] == "number" and not field.get("section") and asks(SALARY, field["label"])


def drafted_short(field: dict[str, Any]) -> bool:
    """Whether Drafting asks a field's value alone: a text or number field, but a number field
    asking the salary (asks_figure)."""
    return field["type"] in SHORT and not asks_figure(field)


def base_answer(label: str, profile: Profile, chosen: str | None) -> tuple[str, str] | None:
    """The name and the text of the base answer a question's label asks for (BASE_QUESTIONS),
    in the language chosen, else the label's; none when the profile has no such base answer."""
    folded = fold(label)
    for name, patterns in BASE_QUESTIONS.items():
        asked = [lang for lang, pattern in patterns.items() if pattern.search(folded)]
        if asked and (answer := profile.base_answers.get(name)):
            return name, answer.en if (chosen or asked[0]) == "en" else answer.fr
    return None


def drafts_open(application: Application) -> bool:
    """Whether the application's texts may be drafted again: drafted, or by hand and not yet
    sent nor dropped, as its texts are generated in any state before (applai.apply.by_hand)."""
    if application.by_hand_at is not None:
        return application.state not in ENDED_STATES
    return application.state == ApplicationState.DRAFTED


def copilot_open(application: Application) -> bool:
    """Whether a copilot application's texts may be adjusted on the candidate's request past
    drafted (applai.texts.adjust): not by hand, and neither sent nor dropped."""
    copilot = application.copilot_at is not None and application.by_hand_at is None
    return copilot and application.state not in ENDED_STATES
