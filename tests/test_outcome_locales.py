import json
from pathlib import Path

import pytest

from applai.agents import FailureKind
from applai.form import form_filler
from applai.offers.triage import NO_DESCRIPTION
from applai.texts import form_reader
from applai.texts.draft.checks import ANSWER_TOO_LONG, INVALID_CITATION, LETTER_STRUCTURE
from applai.texts.prep_sheet import NO_DESCRIPTION as SHEET_NO_DESCRIPTION
from applai.texts.prep_sheet import SHEET_REFUSED
from applai.trace import INTERRUPTED, UNEXPECTED
from applai.training.agent import FEEDBACK_REFUSED

LOCALES = Path(__file__).parents[1] / "frontend" / "src" / "locales"
# Recorded by earlier versions, still in the candidate's database.
PAST = ("exit", "letter_too_long")


def _codes() -> set[str]:
    """The outcomes of a failed run that the Python code names."""
    return {
        *(kind.value for kind in FailureKind),
        *form_filler.AGENT_ERRORS,
        *(code for code in form_reader.SCHEMA["properties"]["error"]["enum"] if code),
        form_reader.TAB_UNUSABLE,
        form_reader.UNREADABLE,
        form_filler.NO_SCREENSHOT,
        form_filler.NOT_LOCKED,
        INVALID_CITATION,
        LETTER_STRUCTURE,
        ANSWER_TOO_LONG,
        NO_DESCRIPTION,
        SHEET_NO_DESCRIPTION,
        SHEET_REFUSED,
        FEEDBACK_REFUSED,
        INTERRUPTED,
        UNEXPECTED,
        *PAST,
    }


@pytest.mark.parametrize("language", ("fr", "en"))
def test_every_outcome_of_a_failed_run_has_a_sentence_in_the_page(language: str):
    words = json.loads((LOCALES / f"{language}.json").read_text(encoding="utf-8"))

    assert sorted(code for code in _codes() if f"message.{code}" not in words) == []
