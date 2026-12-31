"""The contract an offer names, in the profile's words (permanent, fixed_term, internship,
apprenticeship): its title's when that names one traineeship, then the offer's own text, then its
title's, then its description's."""

import re
import unicodedata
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
# Folded phrases whose words name no contract: a company's stage, a permanent job's trainee,
# machine learning.
_NO_CONTRACT = re.compile(
    r"\b(?:(?:early|late|later|mid|growth|seed|series [a-f]|clinical|multi) stages?(?! de | \d)"
    r"|(?:graduate|management) trainees?|(?<!contrat d )(?<!contrat en )apprentissage"
    r" (?:automatique|profond|machine|federe|statistique|continu|par"
    r"|(?:(?:auto|semi|non) )?supervise))\b"
)
# The folded phrases by which a description names the job's own traineeship. The words alone are
# in permanent jobs' too: « culture de l'apprentissage », « hors stages et alternance ».
_DESCRIBED = {
    "internship": re.compile(
        r"\b(?:stage (?:\w+ )?(?:(?:conventionne|remunere|de|d|fin|etudes?|cesure|une|duree"
        r"|minimum|pour|ou) )*(?:\d+|six) (?:(?:a|ou|\d+) )*mois(?! d experience)|ce stage"
        r"|\d+ months? internship|this internship)\b"
    ),
    "apprenticeship": re.compile(
        r"\b(?:contrat (?:d |en )?(?:apprentissage|alternance)|contrat (?:de professionnalisation"
        r"|pro)|(?:alternance|(?<!\bd )apprentissage) (?:de |d une duree de )?\d+ "
        r"(?:(?:a|ou) \d+ )?(?:mois|ans?)(?! d experience)|cette alternance|this apprenticeship)\b"
    ),
}
# LinkedIn's label for a traineeship of either kind, alone on its line of the page read as the
# description: a sentence, or another offer's title, can hold its words.
_LINKEDIN_TRAINEE = re.compile(r"^\s*Stagiaire / Alternant\s*$", re.MULTILINE)
# The line where an ad ends on LinkedIn's page: the other offers after it are not read.
_AD_END = re.compile(
    r"^\s*(?:Activer une alerte emploi pour|Offres similaires|Plus d.offres d.emploi)", re.MULTILINE
)
# With that label, the folded words that make it an apprenticeship, when no phrase names a stage.
_LABELLED_APPRENTICE = re.compile(
    r"\b(?<!ou )(?<!experience )(?<!experiences )en (?:alternance|apprentissage)\b"
)
# What separates a title's parts: « Growth - Stage » is an internship, « growth-stage » is not.
_PARTS = re.compile(r"\s-|-\s|[\N{EN DASH}\N{EM DASH}()\[\]|:/,]")
# Workday's abbreviation for stage opens a title: « STG » then a hyphen or an en dash.
_STG_TITLE = re.compile(r"^\s*STG\s*[-\N{EN DASH}]\s", re.IGNORECASE)


_BOUNDARY = "\x00"
_NON_WORD_OR_BOUNDARY = re.compile(r"[^a-z0-9\x00]+")
_BOUNDARY_SEP = re.compile(r"\s*\x00\s*")


def _named_in(text: str, words: Mapping[str, str]) -> list[str]:
    """The contracts a text names, each once, in the order of words."""
    marked = _PARTS.sub(f" {_BOUNDARY} ", text).replace("\N{RIGHT SINGLE QUOTATION MARK}", " ")
    ascii_only = unicodedata.normalize("NFKD", marked).encode("ascii", "ignore").decode("ascii")
    cleaned = _NON_WORD_OR_BOUNDARY.sub(" ", ascii_only.lower()).strip()
    folded = f" {_BOUNDARY_SEP.sub(' | ', cleaned)} "
    folded = _NO_CONTRACT.sub(" ", folded)
    return list(dict.fromkeys(named for word, named in words.items() if f" {word} " in folded))


def _described(description: str) -> list[str]:
    """The contracts a description names: with LinkedIn's label, an internship unless they
    name only an apprenticeship; else a permanent or fixed-term one by its word, next to no
    word for a traineeship; else a traineeship by one of _DESCRIBED's phrases.
    « stage » is no such word in an English text (« at every stage of the process »)."""
    description = _AD_END.split(description, maxsplit=1)[0]
    folded = _NO_CONTRACT.sub(" ", fold(description))
    phrased = [contract for contract, phrase in _DESCRIBED.items() if phrase.search(folded)]
    if _LINKEDIN_TRAINEE.search(description):
        if "internship" not in phrased and _LABELLED_APPRENTICE.search(folded):
            return ["apprenticeship"]
        return phrased if phrased == ["apprenticeship"] else ["internship"]
    named = _named_in(description, _CONTRACTS)
    if "internship" in named and reads_english(description):
        named = _named_in(description, {k: v for k, v in _CONTRACTS.items() if k != "stage"})
    if not {"permanent", "fixed_term"}.isdisjoint(named):
        return named
    return phrased


def contracts_named(title: str, contract: str | None, description: str | None) -> Iterator[str]:
    """The traineeship the title names when it names only that (a board can call an « Intern »'s
    contract « CDI »; « STG - » is an internship), then the contract the offer's own text names
    when it names only one (a board's « Full-time job / Internship / Apprenticeship » names none),
    then the title's first, then the one its description names when it names only one."""
    titled = _named_in(_STG_TITLE.sub("internship ", title), _TITLE_WORDS)
    if len(titled) == 1 and titled[0] in TRAINEESHIPS:
        yield titled[0]
    own = _named_in(contract or "", _TITLE_WORDS)
    if len(own) == 1:
        yield own[0]
    yield from titled[:1]
    described = _described(description or "")
    if len(described) == 1:
        yield described[0]


def offer_contract_type(
    title: str, contract: str | None, description: str | None = None
) -> str | None:
    """The offer's contract in the profile's words (permanent, fixed_term, internship,
    apprenticeship): the first of contracts_named. None when none names one."""
    return next(contracts_named(title, contract, description), None)
