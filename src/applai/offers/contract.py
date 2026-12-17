"""The contract an offer names, in the profile's words (permanent, fixed_term, internship,
apprenticeship): the offer's own text, then its title's, then its description's."""

import re
from collections.abc import Iterator

from applai.text import fold

# What an offer says of its contract, folded, in the profile's contract words.
_CONTRACTS = {
    **dict.fromkeys(["cdi", "permanent"], "permanent"),
    **dict.fromkeys(["stage", "internship", "intern"], "internship"),
    **dict.fromkeys(["alternance", "apprentissage", "apprenticeship"], "apprenticeship"),
    **dict.fromkeys(["cdd", "fixed term"], "fixed_term"),
}
# Workday's abbreviation for stage opens a title: « STG » then a hyphen or an en dash.
_STG_TITLE = re.compile(r"\s*STG\s*[-\N{EN DASH}]\s", re.IGNORECASE)


def _named_in(text: str) -> list[str]:
    """The contracts a text names, each once, in the order of _CONTRACTS."""
    folded = f" {fold(text)} "
    return list(dict.fromkeys(word for key, word in _CONTRACTS.items() if f" {key} " in folded))


def contracts_named(title: str, contract: str | None, description: str | None) -> Iterator[str]:
    """The contract the offer's own text names, then the one its title names (« STG - » is an
    internship), then the one its description names when it names only one."""
    yield from _named_in(contract or "")[:1]
    yield from _named_in(title)[:1] or (["internship"] if _STG_TITLE.match(title) else [])
    named = _named_in(description or "")
    if len(named) == 1:
        yield named[0]


def offer_contract_type(
    title: str, contract: str | None, description: str | None = None
) -> str | None:
    """The offer's contract in the profile's words (permanent, fixed_term, internship,
    apprenticeship): the offer's own text, then its title's, then its description's. None when
    none names one."""
    return next(contracts_named(title, contract, description), None)
