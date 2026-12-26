"""The fields Drafting drafts, the one that takes the cover letter, and what kind each field is.

Code picks the fields (drafted_fields): open questions are the textareas and the short fields
that are not identity or contact; the cover letter fills the field that asks for one, else a
message asking no question, else a lone file field taking several files, beside the CV, else a
free file field: not a CV nor another named document.
Review blocks that field left empty (applai.form.review.problems). A form with neither moves to
drafted with no agent run. The kinds of field (is_message, is_photo, asks_both, shared_file) and
the patterns of their labels are what Filling and Review match; the pages (page_range, last_page)
count a form read page by page.
"""

import re
from typing import Any

from applai.text import fold
from applai.texts.draft.base import drafted_short
from applai.texts.flat_blocks import flat_indices

# Matched on folded labels (applai.text.fold): the identity fields Filling enters from the profile.
FIRST_NAME = re.compile(r"\b(prenom|first name|given name)\b")
LAST_NAME = re.compile(r"\b(nom de famille|last name|family name|surname)\b")
EMAIL = re.compile(r"\b(e ?mail|courriel)\b")
PHONE = re.compile(
    r"\b(telephone|phone|tel)\b|\b(numero|number)\b.*\b(mobile|portable)\b"
    r"|^(mobile|portable)$"
)
CITY = re.compile(r"\b(ville|city)\b")
# What Drafting also leaves: any name, mobile or link, filled from the profile or left empty.
_OTHER_IDENTITY = re.compile(
    r"\b(nom|name|mobile|url|linkedin|github|site web|website|portfolio)\b"
)
# The address fields, likewise; anchored, so "Adresse de l'entreprise" is not one.
STREET = re.compile(
    r"^((votre|your) )?(adresse( postale)?|address( line 1)?|street( address| name( and type)?)?)$"
)
POSTAL_CODE = re.compile(r"\b(code postal|postal code|zip code|zip|postcode)\b")
COUNTRY = re.compile(r"^((votre|your) )?(pays|country)( de residence| of residence)?$")
# The candidate's own site: neither a company's one nor "Site" alone, which may be a place.
SITE = re.compile(
    r"^(?!site$)(url du |votre |your |other |autre )?((personal )?website"
    r"|site( web| internet)?( personnel)?)( url| link)?$"
)
_LETTER = re.compile(r"\b(cover letter|lettre de motivation|motivation letter)\b")
CV_LABEL = re.compile(r"\b(cv|resume|curriculum)\b")  # a file field for the CV
_PHOTO = re.compile(r"^((votre|your) )?(photo|picture)\b")  # a file field for the candidate's photo
# Likewise, wherever the label says it, unless it names another file (« CV avec photo de profil »).
_PROFILE_PHOTO = re.compile(r"\b((photo|image) de profil|profile (photo|picture|image))\b")
# A file field that names another document, or an import that rewrites the form from its file
# (SmartRecruiters' « Postulez facilement »): it never takes the cover letter.
_OTHER_DOCUMENT = re.compile(
    r"\b(portfolio|diplomes?|diplomas?|releves? de notes|transcripts?)\b"
    r"|^(postulez facilement|easy apply)$"
)
_MESSAGE = re.compile(r"\bmessage\b")
# Where the candidate found the offer: Filling answers it from the offer's source.
SOURCE_QUESTION = re.compile(
    r"\b(how did you (hear|find out|learn) about|comment avez vous (connu|entendu parler"
    r"|trouve)|ou avez vous (vu|trouve|connu))\b"
)

type Fields = list[dict[str, Any]]  # a form's, as applications.form_fields keeps them


def _is_identity(label: str) -> bool:
    shared = (FIRST_NAME, LAST_NAME, EMAIL, PHONE, CITY, STREET, POSTAL_CODE, COUNTRY, SITE)
    return any(p.search(label) for p in (_OTHER_IDENTITY, *shared))


def _whole(fields: Fields) -> tuple[list[int], int | None]:
    """The indexes of the open questions, and of the field the cover letter fills, if any.

    With no field asking for a letter, the first message (is_message) whose label asks no
    question takes the letter, as a field asking for one would; failing that, a lone file
    field taking several files (shared_file), which holds the CV too; failing that, the first
    file field that is not a CV nor another named document (a portfolio, a diploma), open
    questions or not, provided another file field remains for the CV.
    A field of an add-another section or flat experience or education block (flat_blocks) is none:
    Filling plans it. Nor is a question on where the candidate found the offer: Filling answers it.
    """
    questions, asked, files = list[int](), list[int](), list[int]()
    flat = flat_indices(fields)
    for index, field in [(i, f) for i, f in enumerate(fields) if i not in flat]:
        label, kind = fold(field["label"]), field["type"]
        if (field.get("section") and kind != "file") or SOURCE_QUESTION.search(label):
            continue
        if kind in ("text", "textarea", "file") and _LETTER.search(label):
            asked.append(index)
        elif kind == "textarea" or (drafted_short(field) and not _is_identity(label)):
            questions.append(index)
        elif kind == "file" and not is_photo(field):
            files.append(index)
    if asked:  # a letter asked as a file too goes to the file, which Filling attaches as a PDF
        return questions, next((i for i in asked if fields[i]["type"] == "file"), asked[0])
    messages = [i for i in questions if is_message(fields[i]) and "?" not in fields[i]["label"]]
    if messages:
        return [i for i in questions if i != messages[0]], messages[0]
    if (shared := shared_file(fields)) is not None:
        return questions, shared
    others = [i for i in files if not CV_LABEL.search(fold(fields[i]["label"]))]
    others = [i for i in others if not _OTHER_DOCUMENT.search(fold(fields[i]["label"]))]
    # the CV keeps a file field of its own: a lone file field is its slot, not the letter's
    return questions, others[0] if others and len(files) > 1 else None


def drafted_fields(
    fields: Fields, page: range | None = None, letter_taken: bool = False
) -> tuple[list[int], int | None]:
    """The indexes of the open questions and of the field the cover letter fills, if any, of
    the whole form or of a page alone, indices counted across pages. A page's message stays a
    question when a cover letter is already stored (an earlier page took it). A free file
    field takes the letter as on the whole form, as Filling and Review read it: the CV's field
    may be on another page."""
    if page is None:
        return _whole(fields)
    questions, letter = _whole(fields[page.start : page.stop])
    questions = [i + page.start for i in questions]
    if letter is not None:
        letter += page.start
    if letter is None or _free_file(fields[letter]):
        whole = _whole(fields)[1]
        free = whole is not None and whole in page and _free_file(fields[whole])
        return questions, whole if free else None
    taken = is_message(fields[letter]) and not _LETTER.search(fold(fields[letter]["label"]))
    if taken and letter_taken:
        return sorted([*questions, letter]), None
    return questions, letter


def _free_file(field: dict[str, Any]) -> bool:
    """Whether a file field takes the letter as a free slot, its label not asking for one."""
    return field["type"] == "file" and not _LETTER.search(fold(field["label"]))


def shared_file(fields: Fields) -> int | None:
    """The form's only file field when it takes several files (multiple) and does not ask for
    a letter alone: it holds the CV, then the cover letter (applai.form.filling)."""
    files = [i for i, field in enumerate(fields) if field["type"] == "file" and not is_photo(field)]
    if len(files) != 1 or not fields[files[0]].get("multiple"):
        return None
    return None if _LETTER.search(fold(fields[files[0]]["label"])) else files[0]


def is_photo(field: dict[str, Any]) -> bool:
    """Whether a field is a file field asking for the candidate's photo (« Photo », « Profile
    image »): Filling attaches cv/photo.jpg there, and it is neither the CV's nor the letter's."""
    label = fold(field["label"])
    others = (CV_LABEL, _LETTER, _OTHER_DOCUMENT)
    profile = _PROFILE_PHOTO.search(label) and not any(p.search(label) for p in others)
    return field["type"] == "file" and bool(_PHOTO.search(label) or profile)


def asks_both(field: dict[str, Any]) -> bool:
    """Whether a file field asks for the CV and the cover letter together (« CV et lettre de
    motivation »): it holds both, the CV first (applai.form.filling)."""
    label = fold(field["label"])
    return field["type"] == "file" and bool(CV_LABEL.search(label) and _LETTER.search(label))


def is_message(field: dict[str, Any]) -> bool:
    """Whether a field asks for a message to the company: a textarea labeled message."""
    return field["type"] == "textarea" and bool(_MESSAGE.search(fold(field["label"])))


def page_range(fields: Fields, page: int) -> range:
    """The indices of a page's fields; an empty range at the end for a page not stored."""
    on = [index for index, field in enumerate(fields) if field.get("page") == page]
    return range(on[0], on[-1] + 1) if on else range(len(fields), len(fields))


def last_page(fields: Fields | None) -> int | None:
    """The last page stored of a form read page by page; none for a form read at once."""
    return fields[-1].get("page") if fields else None
