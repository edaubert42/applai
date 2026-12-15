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


# Countries an offer's company may end with, folded, as words.
_COUNTRIES = {
    ("france",), ("belgique",), ("belgium",), ("suisse",), ("switzerland",), ("luxembourg",),
    ("canada",), ("allemagne",), ("germany",), ("espagne",), ("spain",), ("italie",), ("italy",),
    ("royaume", "uni"), ("uk",), ("united", "kingdom"), ("etats", "unis"), ("usa",),
}  # fmt: skip


def _without_country(words: list[str]) -> list[str]:
    """The words without one trailing country, and the « en »/« in » before it, when a word stays
    before them."""
    for country in _COUNTRIES:
        size = len(country)
        if len(words) > size and tuple(words[-size:]) == country:
            rest = words[:-size]
            if len(rest) > 1 and rest[-1] in {"en", "in"}:
                rest = rest[:-1]
            return rest
    return words


def names_company(text: str, company: str) -> bool:
    """Whether text names the company, folded: its words without one trailing legal form, then one
    trailing country (« Brightlake » for « Brightlake SAS », « Brightlake en France »); a name that
    is only a legal form or a country is matched whole, an empty one never."""
    words = fold(company).split()
    if len(words) > 1 and words[-1] in _LEGAL_FORMS:
        words = words[:-1]
    words = _without_country(words)
    return bool(words) and has_words(text, " ".join(words))


def slugify(title: str) -> str:
    """Turn a job title into a lowercase, ASCII, hyphen-separated slug."""
    decomposed = unicodedata.normalize("NFKD", title)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return _NOT_ALPHANUMERIC.sub("-", ascii_only.lower()).strip("-")
