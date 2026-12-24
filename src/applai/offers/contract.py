"""The contract an offer names, in the profile's words (permanent, fixed_term, internship,
apprenticeship): its title's when that names one traineeship, then the offer's own text, then its
title's, then its description's."""

import re
from collections.abc import Iterator, Mapping

from applai.text import fold, reads_english

TRAINEESHIPS = ("internship", "apprenticeship")  # offers paying a stipend, not a salary
# What an offer says of its contract, folded, in the profile's contract words.
_CONTRACTS = {
    **dict.fromkeys(["cdi", "permanent"], "permanent"),
    **dict.fromkeys(["stage", "internship", "intern"], "internship"),
    **dict.fromkeys(["alternance", "apprentissage", "apprenticeship"], "apprenticeship"),
    **dict.fromkeys(["contrat de professionnalisation", "contrat pro"], "apprenticeship"),
    **dict.fromkeys(["cdd", "fixed term"], "fixed_term"),
}
# Read in a title and in the offer's own text too, never in a description: a permanent job's can
# say « vous encadrez un alternant ».
_INTERNS = "stages internships interns stagiaire stagiaires trainee trainees traineeship pfe tfe"
_APPRENTICES = (
    "alternances alternant alternants alternante alternantes apprenti apprentis apprentie "
    "apprenties apprentice apprentices apprenticeships"
)
_TITLE_WORDS = _CONTRACTS | {
    **dict.fromkeys(_INTERNS.split(), "internship"),
    **dict.fromkeys([*_APPRENTICES.split(), "work study"], "apprenticeship"),
}
# These mean something else too (« Series B stage », « apprentissage fédéré »): a title's only words
# for a contract, they do not win over the source's.
_UNSURE = {"stage", "stages", "apprentissage", "trainee", "trainees"}
_SURE_WORDS = {word: named for word, named in _TITLE_WORDS.items() if word not in _UNSURE}
# Folded phrases whose words name no contract.
_NO_CONTRACT = re.compile(
    r"\b(?:(?:early|late|mid|growth|seed|multi) stage|(?:graduate|management) trainee"
    r"|apprentissage (?:automatique|profond|supervise|par renforcement|statistique))\b"
)
# Workday's abbreviation for stage opens a title: « STG » then a hyphen or an en dash.
_STG_TITLE = re.compile(r"^\s*STG\s*[-\N{EN DASH}]\s", re.IGNORECASE)


def _named_in(text: str, words: Mapping[str, str]) -> list[str]:
    """The contracts a text names, each once, in the order of words. « stage » names none
    in an English text (« an exciting stage of growth »)."""
    folded = f" {_NO_CONTRACT.sub(' ', fold(text))} "
    found = {k: w for k, w in words.items() if f" {k} " in folded}
    if "stage" in found and reads_english(text):  # asked last: it reads the whole text again
        del found["stage"]
    return list(dict.fromkeys(found.values()))


def contracts_named(title: str, contract: str | None, description: str | None) -> Iterator[str]:
    """The traineeship the title surely names, and only that (a board can call an « Intern »'s
    contract « CDI »; « STG - » is an internship), then the contract the offer's own text names
    when it names only one (a board's « Full-time job / Internship / Apprenticeship » names none),
    then the title's first, then the one its description names when it names only one."""
    title = _STG_TITLE.sub("internship ", title)
    titled = _named_in(title, _TITLE_WORDS)
    if titled == _named_in(title, _SURE_WORDS) and len(titled) == 1 and titled[0] in TRAINEESHIPS:
        yield titled[0]
    own = _named_in(contract or "", _TITLE_WORDS)
    if len(own) == 1:
        yield own[0]
    yield from titled[:1]
    named = _named_in(description or "", _CONTRACTS)
    if len(named) == 1:
        yield named[0]


def offer_contract_type(
    title: str, contract: str | None, description: str | None = None
) -> str | None:
    """The offer's contract in the profile's words (permanent, fixed_term, internship,
    apprenticeship): the first of contracts_named. None when none names one."""
    return next(contracts_named(title, contract, description), None)
