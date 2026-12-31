"""Small text helpers."""

import re
import unicodedata
from collections.abc import Iterable
from difflib import SequenceMatcher

_NOT_ALPHANUMERIC = re.compile(r"[^a-z0-9]+")


def plain(text: str) -> str:
    """Lowercase, without accents, every other character kept (C# stays apart from C++)."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch)).lower()


def fold(text: str) -> str:
    """Lowercase, without accents, words separated by single spaces: for comparing wordings."""
    # The curly apostrophe is not ASCII: dropped below, it would glue the two words around it.
    apart = text.replace("\N{RIGHT SINGLE QUOTATION MARK}", " ")
    decomposed = unicodedata.normalize("NFKD", apart)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return _NOT_ALPHANUMERIC.sub(" ", ascii_only.lower()).strip()


# Words of one language that are not words of the other, counted to tell a text's language.
_FRENCH_WORDS = frozenset({
    "le", "la", "les", "des", "du", "un", "une", "et", "pour", "avec", "dans", "nous", "vous",
    "votre", "notre", "vos", "nos", "sur", "au", "aux", "que", "qui", "est", "sont", "ou", "ce",
    "cette", "ses", "par",
})  # fmt: skip
_ENGLISH_WORDS = frozenset({
    "the", "and", "of", "to", "for", "with", "you", "your", "our", "we", "are", "is", "will", "an",
    "this", "that", "be", "as", "or", "from", "by", "their",
})  # fmt: skip


def reads_english(text: str) -> bool:
    """Whether text has more common English words than French ones; a tie or no word is French."""
    words = fold(text).split()
    return sum(w in _ENGLISH_WORDS for w in words) > sum(w in _FRENCH_WORDS for w in words)


def has_words(text: str, words: str) -> bool:
    """Whether the words of `words`, in that order, appear whole in text, folded."""
    return f" {fold(words)} " in f" {fold(text)} "


# An offer's gender marker, in any case and spacing: H/F, F/H, M/F, each with an optional /X, (e),
# /e (form.review_form).
GENDER_MARKER = re.compile(
    r"\b(?:[HF]\s*/\s*[HF]|M\s*/\s*F)(?:\s*/\s*X)?\b|\(\s*e\s*\)|/\s*e\b", re.IGNORECASE
)
_EMPTY_PARENS = re.compile(r"\(\s*\)")
_DANGLING = re.compile(r"[\s\-:|,\N{EN DASH}\N{EM DASH}]+$")
# Inclusive writing: one or two letter groups after a middle dot stuck to a word (·se, ·rice·s).
_MIDDLE_DOT_SUFFIX = re.compile(r"(?<=\w)(?:·[^\W\d_]+){1,2}")


def without_gender_marker(title: str) -> str:
    """title without its gender marker (GENDER_MARKER) and its middle-dot suffixes, so in the
    masculine form: Ingénieur(e) gives Ingénieur, Développeur·se gives Développeur; any other slash
    or middle dot (« Data · IA ») stays."""
    bare = _EMPTY_PARENS.sub("", _MIDDLE_DOT_SUFFIX.sub("", GENDER_MARKER.sub("", title)))
    return _DANGLING.sub("", " ".join(bare.split())) or title


# Legal forms dropped from the end of a company's name, folded.
_LEGAL_FORMS = {"sas", "sasu", "sa", "sarl", "snc", "inc", "ltd", "llc", "gmbh", "se", "group",
                "groupe", "epic"}  # fmt: skip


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
    return bool(companies_named(text, [company]))


def companies_named(text: str, companies: Iterable[str]) -> set[str]:
    """Those of the companies that text names (names_company). The text is folded once, whatever
    their number: a long mail is matched against every sent application."""
    names = {company: _spellings(" ".join(_company_words(company))) for company in companies}
    found = phrases_in(text, (name for spellings in names.values() for name in spellings))
    return {company for company, spellings in names.items() if spellings & found}


# A folded elided article (« l atelier »), which a mail address glues to its word (latelier).
_ELIDED = re.compile(r"\b([ld]) ")


def _spellings(name: str) -> set[str]:
    """A folded company name, its elided articles apart and glued. A text is never glued: its
    « d'une » would name the company « Dune »."""
    return {name, _ELIDED.sub(r"\1", name)}


# What a company's name may start with that names no company, folded.
_GENERIC_STARTS = {"groupe", "group", "cabinet", "banque"}


def company_starts(company: str) -> set[str]:
    """The first word of a company's name, folded, after a generic one (« bruyere » for « Groupe
    Bruyère »), with its elided article in both spellings (« l atelier » and « latelier »); none
    when there is no other."""
    words = fold(company).split()
    at = next((i for i, word in enumerate(words) if word not in _GENERIC_STARTS), None)
    if at is None:
        return set()
    elided = words[at] in {"l", "d"} and len(words) > at + 1
    return _spellings(" ".join(words[at : at + 2 if elided else at + 1]))


def phrases_in(text: str, phrases: Iterable[str]) -> set[str]:
    """Those of the phrases, already folded, that text has as whole words in that order; an empty
    one never. The text is folded once, whatever their number."""
    folded = f" {fold(text)} "
    return {phrase for phrase in phrases if phrase and f" {phrase} " in folded}


def same_company(name: str, company: str) -> bool:
    """Whether two names name one company, folded, each without one trailing legal form, then
    one trailing country (« Brightlake SAS » and « BRIGHTLAKE »); an empty name, none."""
    words = _company_words(name)
    return bool(words) and words == _company_words(company)


def company_written(company: str) -> str:
    """A company's name as it is written, without the legal form and the country names_company
    leaves out (« L'Atelier » for « L'Atelier SAS »): for a search that does not fold."""
    name = " ".join(_company_words(company))
    cuts = (company[:end] for end in range(1, len(company)))
    return next((cut for cut in cuts if fold(cut) == name), company)


def _company_words(company: str) -> list[str]:
    """A company's folded words, without one trailing legal form, then one trailing country."""
    words = fold(company).split()
    if len(words) > 1 and words[-1] in _LEGAL_FORMS:
        words = words[:-1]
    return _without_country(words)


def slugify(title: str) -> str:
    """Turn a job title into a lowercase, ASCII, hyphen-separated slug."""
    decomposed = unicodedata.normalize("NFKD", title)
    ascii_only = decomposed.encode("ascii", "ignore").decode("ascii")
    return _NOT_ALPHANUMERIC.sub("-", ascii_only.lower()).strip("-")


def word_diff(before: str, after: str) -> list[dict[str, str]]:
    """after against before, word by word: equal, delete and insert runs, in order."""
    old, new = before.split(), after.split()
    diff: list[dict[str, str]] = []
    for tag, i1, i2, j1, j2 in SequenceMatcher(a=old, b=new, autojunk=False).get_opcodes():
        if tag == "equal":
            diff.append({"op": "equal", "text": " ".join(old[i1:i2])})
            continue
        if i2 > i1:
            diff.append({"op": "delete", "text": " ".join(old[i1:i2])})
        if j2 > j1:
            diff.append({"op": "insert", "text": " ".join(new[j1:j2])})
    return diff
