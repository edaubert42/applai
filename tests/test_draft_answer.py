"""A drafted answer's length limits: the words its label states, and ANSWER_WORDS."""

from typing import Any

import pytest

from applai.texts.draft.answer import QUESTION, length_problem


def _textarea(label: str) -> dict[str, Any]:
    return {"label": label, "type": "textarea", "required": False, "options": []}


def _words(count: int) -> str:
    return " ".join(["mot"] * count)


@pytest.mark.parametrize(
    ("label", "words", "limit"),
    [("Why us? (100 words max)", 101, 100), ("Pourquoi nous ? 100 mots maximum", 101, 100),
     ("Why us? (250 words max)", 201, 200), ("Why us? (1,000 words max)", 201, 200),
     ("Question 2 (100 words max)", 101, 100), ("Motivation question (100 words max)", 101, 100),
     ("Why us? Max 100 words, min 50 words", 101, 100),
     ("Why us? 50 words minimum, 100 words maximum", 101, 100),
     ("Why us? No more than 100 words", 101, 100),
     ("Pourquoi nous ? Pas plus de 100 mots", 101, 100),
     ("Why us? 50 words min 100 words max", 101, 100),
     ("Why us? min 50 words max 100 words", 101, 100),
     ("Motivation (1 100 mots max)", 201, 200), ("Question 2 100 words max", 101, 100),
     ("Why us? max 100 words 50 words min", 101, 100),
     ("Why us? min 50 words 100 words max", 101, 100),
     ("Why us? A maximum of 100 words", 101, 100),
     ("Why us? Max 100 words. Min 50 words", 101, 100),
     ("Why us? 50 words. Max 100 words", 101, 100), ("Why us? (100-word limit)", 101, 100),
     ("Why us? Under 100 words", 101, 100), ("Why us? Not over 100 words", 101, 100)],
    ids=["100-words", "100-mots", "250-words", "1000-words", "numbered-question",
         "question-then-limit", "max-then-min", "min-then-max", "no-more-than", "pas-plus-de",
         "unpunctuated-min-after", "unpunctuated-min-before", "1-100-mots",
         "unpunctuated-numbered-question", "mixed-max-before", "mixed-min-before",
         "a-maximum-of", "max-then-min-sentences", "bare-then-max-sentences", "word-limit",
         "under", "not-over"],
)  # fmt: skip
def test_a_limit_in_words_in_the_label_refuses_over_the_lower_of_it_and_200(
    label: str, words: int, limit: int
):
    field = _textarea(label)

    problem = length_problem(QUESTION, field, _words(words))

    assert problem == f"the answer has {words} words, more than {limit}"
    assert length_problem(QUESTION, field, _words(limit)) is None


@pytest.mark.parametrize(
    "label",
    [
        "Why us? (minimum 100 words)",
        "Pourquoi nous ? Au moins 100 mots",
        "Why us? 100 words min",
        "Why us? 100 words minimum, 300 words maximum",
        "Why us? (Min. 100 words)",
        "Why us? Minimum: 100 words",
        "Why us? 100 words (minimum)",
        "Why us? A minimum of 100 words",
        "Why us? 100 words or more",
        "Why us? No fewer than 100 words",
        "Pourquoi nous ? Pas moins de 100 mots",
        "Why us? 300 words. Minimum 100 words",
        "Why us? 300 words. At least 100 words",
        "Why us? (100+ words)",
        "Why us? 100 words required",
        "Why us? Not under 100 words",
        "Why us? It should not be under 100 words",
        "Why us? Minimum word limit: 100 words",
        "Why us? Don't go under 100 words",
    ],
    ids=[
        "minimum-before",
        "au-moins",
        "min-after",
        "min-then-a-max-over-it",
        "min-dot",
        "minimum-colon",
        "minimum-in-brackets",
        "a-minimum-of",
        "or-more",
        "no-fewer-than",
        "pas-moins-de",
        "bare-then-minimum",
        "bare-then-at-least",
        "100-plus",
        "unknown-wording",
        "not-under",
        "negation-apart-from-its-bound",
        "two-bounds-one-number",
        "contracted-negation",
    ],
)
def test_a_number_of_words_the_label_does_not_state_as_a_maximum_is_no_limit(label: str):
    assert length_problem(QUESTION, _textarea(label), _words(150)) is None
