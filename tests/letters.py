"""A test letter's body made as long as Drafting accepts (applai.texts.drafting.LETTER_WORDS)."""

from typing import Any

type Paragraphs = list[list[dict[str, Any]]]


def padded(paragraphs: Paragraphs, words: int = 220) -> Paragraphs:
    """The paragraphs, their last sentence followed by filler words up to about words in all:
    220 for a letter (200 to 250), 175 for a short one (150 to 200)."""
    count = sum(len(sentence["text"].split()) for paragraph in paragraphs for sentence in paragraph)
    *others, [*before, last] = paragraphs
    return [*others, [*before, {**last, "text": last["text"] + " encore" * (words - count)}]]
