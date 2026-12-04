"""Small text helpers."""

import re
import unicodedata

_NOT_ALPHANUMERIC = re.compile(r"[^a-z0-9]+")


def fold(text: str) -> str:
    """Lowercase, without accents, words separated by single spaces: for comparing wordings."""
    decomposed = unicodedata.normalize("NFKD", text)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return _NOT_ALPHANUMERIC.sub(" ", ascii_only.lower()).strip()


def has_words(text: str, words: str) -> bool:
    """Whether the words of `words`, in that order, appear whole in text, folded."""
    return f" {fold(words)} " in f" {fold(text)} "


# Legal forms dropped from the end of a company's name, folded.
_LEGAL_FORMS = {"sas", "sasu", "sa", "sarl", "snc", "inc", "ltd", "llc", "gmbh", "se", "group",
                "groupe"}  # fmt: skip


def names_company(text: str, company: str) -> bool:
    """Whether text names the company, folded: its words without one trailing legal form
    (« Brightlake » for « Brightlake SAS »); a name that is only a legal form is matched whole,
    an empty one never."""
    words = fold(company).split()
    if len(words) > 1 and words[-1] in _LEGAL_FORMS:
        words = words[:-1]
    return bool(words) and has_words(text, " ".join(words))


def slugify(title: str) -> str:
    """Turn a job title into a lowercase, ASCII, hyphen-separated slug."""
    decomposed = unicodedata.normalize("NFKD", title)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return _NOT_ALPHANUMERIC.sub("-", ascii_only.lower()).strip("-")
