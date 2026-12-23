"""What code fills from the profile and the offer (by_code), and what it leaves to the agents
(choice_fields): the plan's actions of applai.form.filling.

Code maps what it knows: identity fields from the profile, each checked answer to its field,
the CV and the cover letter to file fields. The form's own choice fields with options (select,
radio, checkbox: choice_fields) get no action: the form_filler agent picks them in the page
(applai.form.form_filler), or on a form the extension read the choice_picker, as it is planned
(applai.texts.choice_picker). A select of the phone's country code beside a phone field is the
exception: code picks the option holding the profile's code (+33) and enters the phone without
it. Read with no options (the page fills them in later), it is chosen by the code and the
country's name, matched in the page, and the phone carries dial: not held, it is typed with its
code. Code ticks a required privacy box (consent_boxes).

A link field (LinkedIn, GitHub) Drafting leaves to identity is filled from the base answers of
the same name, the candidate's own site or portfolio (« Site web », « Portfolio URL ») from the
github or website one (_links); with none, or for a company's website, it stays empty, for the
candidate.

A number field the salary base question asks (applai.texts.draft.base.asks_figure), outside
an add-another section, gets a yearly figure in digits alone (salary_fills); any other number
field is a short field, as a text one. When the offer's salary or its
description gives a yearly range in euros, the figure is the profile's targets.salary.minimum
when it is inside, else the range's top; with no range, it is targets.salary.announced. Without
that key the field gets no action: it stays empty, and Review blocks it when it is required
(applai.form.review_form). A text field keeps the base answer's sentence (applai.texts.drafting).
"""

import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from applai.form.fill_files import CV, PHOTO, lists_cvs
from applai.form.workday import (
    CHOICES,
    DEVICE,
    HINT,
    Labels,
    WorkdayRows,
    site_device_type,
    site_rows,
    workday_label,
)
from applai.models import Offer
from applai.profile import Identity, Profile, Salary
from applai.text import fold
from applai.texts.draft.answer import COVER_LETTER
from applai.texts.draft.base import asks_figure
from applai.texts.draft.fields import (
    COUNTRY,
    POSTAL_CODE,
    SOURCE_QUESTION,
    STREET,
    asks_both,
    is_photo,
    shared_file,
)
from applai.texts.flat_blocks import flat_indices

# Matched on folded labels, in this order; email and phone fields also by their type.
_FIRST_NAME = re.compile(r"\b(prenom|first name|given name)\b")
_PHONE = re.compile(
    r"\b(telephone|phone|tel)\b|\b(numero|number)\b.*\b(mobile|portable)\b"
    r"|^(mobile|portable)$"
)
# A select of its own for the phone's country code, and the profile's phone split at its first
# space: "+33 6 00 00 00 00" is the code "+33" and the number "6 00 00 00 00".
_DIAL_SELECT = re.compile(r"\b(indicatif|country (phone )?code|dial(l)?ing code|phone code)\b")
_DIAL_PHONE = re.compile(r"^(\+[0-9]+)\s+(\S.*)$")
_EXTENSION = re.compile(r"\b(extension|poste|ext)\b")  # a phone's extension: no number of its own
_IDENTITY: list[tuple[re.Pattern[str], Callable[[Identity], str]]] = [
    (_FIRST_NAME, lambda i: i.first_name),
    (re.compile(r"\b(nom de famille|last name|family name|surname)\b"), lambda i: i.last_name),
    (re.compile(r"\b(e ?mail|courriel)\b"), lambda i: i.email),
    (_PHONE, lambda i: i.phone),
    (re.compile(r"\b(ville|city)\b"), lambda i: i.city),
    (STREET, lambda i: i.street or ""),
    (POSTAL_CODE, lambda i: i.postal_code or ""),
    (COUNTRY, lambda i: i.country or ""),
]  # fmt: skip
# The candidate's own name, as Drafting leaves it to identity: the last name when the form
# also asks for the first one, else the full name. "Nom de l'école" is not one.
_FULL_NAME = re.compile(  # holds "prenom", yet asks both names: tried before _IDENTITY
    r"^((votre|your) )?(nom complet|full name)$|^(nom et prenom|prenom et nom)$"
)
_NAME = re.compile(r"^((votre|your) )?(nom|name)$")
# The links a field asks, matched in this order. The candidate's own site or portfolio: neither a
# company's one nor "Site" alone, which may be a place.
_LINKS = (
    ("linkedin", re.compile(r"\blinkedin\b")),
    ("github", re.compile(r"\bgithub\b")),
    ("portfolio", re.compile(r"^(votre |your |personal )?(website or )?portfolio( url| link)?$")),
    (
        "website",
        re.compile(
            r"^(?!site$)(url du |votre |your |other |autre )?((personal )?website"
            r"|site( web| internet)?( personnel)?)( url| link)?$"
        ),
    ),
)
_CV = re.compile(r"\b(cv|resume|curriculum)\b")
_SKILLS = re.compile(r"^((type to )?add )?skills$|^competences$|\bajouter des competences$")
_CONSENT = re.compile(
    r"\b(privacy|confidentialite|donnees personnelles|personal data|rgpd|gdpr"
    r"|mes donnees|traitees|processed)\b"
)
# The candidate says yes, then their own CV or application is kept for a stated time, with no word
# of refusal between the two. fold drops a curly apostrophe: jaccepte is a yes, wont a refusal.
_AGREES = re.compile(
    r"\b(i ((hereby|also|expressly|explicitly|freely) )*(agree|accept|consent|authori[sz]e|allow)"
    r"|j ?(accepte|autorise)|je consens)\b"
)
_MINE = r"\b(my|mon|ma) (cv|resume|application|candidature|profile?|data)"
_KEPT = re.compile(
    rf"{_MINE} ((soit|to|may|can|will|is|be|being) )*(conservee?|gardee?|retained|kept|stored)\b"
    rf"|\b(keep|retain|stor|conserv|gard)(e|er|s|es|ing)? {_MINE}\b"
)
_REFUSES = re.compile(
    r"\b(not|no|never|ne|n|pas|aucun\w*|refus\w*|object\w*|\w*oppos\w*|cannot|\w+n t"
    r"|(do|does|did|wo|ca|would|could|should|is|are|must|may|need|has|have)nt)\b"
)
YEARLY = 10_000  # a figure below is a month's, a day's or an hour's pay, not a year's
_EURO = r"(?:€|\beur(?:os?)?\b)"
_THOUSAND = r"\d{1,3}(?:[\s.,]\d{3})+"  # 40 000, with a no-break space too, 40.000 or 40,000
_AMOUNT = rf"({_THOUSAND}|\d+(?:[.,]\d+)?)\s?(k\b)?"
_TO = r"(?:[-\N{EN DASH}\N{EM DASH}]|\bà\b|\bto\b|\band\b|\bet\b)"
# Two amounts, each with € or EUR before or after it, or neither: the range must have one.
_ONE = rf"({_EURO}\s?)?{_AMOUNT}\s?({_EURO})?"
# The pay word nearest before a range in its sentence says whose it is: a bonus's or the salary's.
# A salary word right after a bonus word is the bonus's (Variable compensation, Bonus package).
_BONUS = r"prime|bonus|variable|intéressement|participation"
_SALARY = r"salaire|salary|rémunération|remuneration|package|fixe|compensation"
_PAY = re.compile(rf"\b(?:((?:{_BONUS})(?:\s+(?:{_SALARY}))?)|{_SALARY})", re.IGNORECASE)
_RANGE = re.compile(rf"(?<![\d.,]){_ONE}\s*{_TO}\s*{_ONE}", re.IGNORECASE)


def salary_fills(fields: list[dict[str, Any]], salary: Salary, offer: Offer) -> dict[int, str]:
    """The figure each number field asking the salary gets, by its index; none without one."""
    asked = [i for i, field in enumerate(fields) if asks_figure(field)]
    figure = salary_figure(salary, offer) if asked else None
    return {} if figure is None else {i: str(figure) for i in asked}


def salary_figure(salary: Salary, offer: Offer) -> int | None:
    """The yearly figure code enters for the offer: the profile's minimum when inside the offer's
    yearly range in euros, else the range's top; with no range, announced; none without it."""
    found = _yearly_range(f"{offer.salary or ''}\n{offer.description or ''}")
    if found is None:
        return salary.announced
    return salary.minimum if found[0] <= salary.minimum <= found[1] else found[1]


def consent_boxes(fields: list[dict[str, Any]]) -> dict[int, str]:
    """Each required consent box of fields, by its index, with the label that ticks it (#1015).

    A checkbox with no options, required, whose label consents to the privacy policy or to the
    use of personal data (privacy, confidentialité, données personnelles, personal data, RGPD,
    GDPR), or to the candidate's data being processed (mes données, traitées, processed; #1071,
    a box without « personnelles »), or to the CV or application being kept (#1298): the plan
    ticks it with its own label
    (applai.form.code_fields.by_code), and final validation shows it among the filled fields. An
    optional box (a talent pool, a newsletter) is never ticked, nor any other required lone box:
    Review blocks that one while the page shows it empty."""
    return {
        index: field["label"]
        for index, field in enumerate(fields)
        if field["type"] == "checkbox"
        and not field["options"]
        and field.get("required")
        and _consents(fold(field["label"]))
    }


def _consents(label: str) -> bool:
    """Whether a box's folded label consents to the use of personal data, or to the CV kept."""
    yes = _AGREES.search(label)
    kept = yes and _KEPT.search(label, yes.end())
    if yes and kept and not _REFUSES.search(label, yes.end(), kept.end()):
        return True
    return _CONSENT.search(label) is not None


def _yearly_range(text: str) -> tuple[int, int] | None:
    """The first range in euros of the text whose figures are yearly, low then high; none."""
    for match in _RANGE.finditer(text):
        before, low, low_k, after, before_high, high, high_k, end = match.groups()
        if not (before or after or before_high or end):
            continue  # no currency: maybe not euros, maybe not a salary
        clause = re.split(r"[;\n]|\.\s", text[: match.start()])[-1]
        words = _PAY.findall(clause)
        if words and words[-1]:
            continue  # a bonus range, not the salary
        top = _euros(high, high_k)  # 40-50k: the k is both's
        bottom = _euros(low, low_k or (high_k if _euros(low, None) < 1000 else None))
        if YEARLY <= bottom <= top:
            return round(bottom), round(top)
    return None


def _euros(amount: str, thousands: str | None) -> float:
    """An amount as written (40 000, 40,000, or 42,5 before a k), in euros."""
    if re.fullmatch(_THOUSAND, amount):
        value = float(re.sub(r"\D", "", amount))
    else:
        value = float(amount.replace(",", "."))
    return value * 1000 if thousands else value


class FillAction(BaseModel):
    """One field to fill. There is no kind to click or send: the extension never sends."""

    model_config = ConfigDict(extra="forbid")

    field: int  # its index in the fields to fill (Application.fields_to_fill)
    label: str
    kind: Literal["fill", "choose", "attach"]  # type a text, pick options, attach a file
    value: str | list[str]  # the text; the options picked, the field's own; the file's slot
    # A phone entered without its code: the index of the country-code select the page read with
    # no options. Not held, the extension types the phone with its code (value[0] of the select).
    dial: int | None = None
    # A Workday search list's rows: for row i of value, the labels the extension searches after
    # it, in order, stopping at the first row found (applai.form.workday.site_rows).
    alternatives: list[list[str]] | None = None


def _asks_full_name(raw_label: str) -> bool:
    return bool(_FULL_NAME.search(fold(HINT.sub(" ", raw_label))))


def _identity(field: dict[str, Any], identity: Identity, asks_first: bool) -> str | None:
    label = fold(field["label"])
    if _EXTENSION.search(label):
        return None
    if field["type"] in ("email", "phone"):
        return identity.email if field["type"] == "email" else identity.phone
    if _asks_full_name(field["label"]):
        return f"{identity.first_name} {identity.last_name}"
    if value := next((get(identity) for pattern, get in _IDENTITY if pattern.search(label)), None):
        return value
    if _NAME.search(label):
        return identity.last_name if asks_first else f"{identity.first_name} {identity.last_name}"
    return None


def _links(labels: dict[int, str], profile: Profile) -> dict[int, str]:
    """The base answer's link of each field asking one, by its index, from the folded labels.

    GitHub comes first: with no field of its own, it takes the portfolio's, else the first site's.
    The other site and portfolio fields get the website, or GitHub when the profile has none."""
    asked = {
        i: name
        for i, label in labels.items()
        if (name := next((n for n, p in _LINKS if p.search(label)), None))
    }
    own = {name: answer.fr for name, answer in profile.base_answers.items()}
    order = ("github", "portfolio", "website")
    first = next((i for name in order for i, n in asked.items() if n == name), None)
    links = {
        i: own.get(name)
        if name in ("linkedin", "github")
        else (own.get("github") if i == first else None) or own.get("website") or own.get("github")
        for i, name in asked.items()
    }
    return {i: link for i, link in links.items() if link}


def by_code(  # noqa: C901, PLR0913 - one pass over the fields; each argument a planning input
    fields: list[dict[str, Any]], answers: dict[int, tuple[str, str]], profile: Profile, cv: bool,
    source: str | None = None, cleared: frozenset[int] = frozenset(), photo: bool = False,
) -> list[FillAction]:  # fmt: skip
    """The actions code plans; choice fields are the form_filler's. A text field asking
    where the candidate found the offer, which Drafting leaves, gets the offer's source. A
    cleared field (its answer left blank by Drafting or the candidate) stays blank: nothing is
    planned, but the CV a lone field taking several files holds before its letter. A photo
    field gets the photo when the candidate has one (photo), else nothing."""
    files = [i for i, field in enumerate(fields) if field["type"] == "file"
             and not is_photo(field) and i not in answers and i not in cleared]  # fmt: skip
    cvs = [i for i in files if _CV.search(fold(fields[i]["label"]))] or files[:1]
    if not cvs and (shared := shared_file(fields)) is not None:
        cvs = [shared]
    asks_first = any(
        _FIRST_NAME.search(fold(field["label"])) and not _asks_full_name(field["label"])
        for field in fields
    )
    flat = flat_indices(fields)  # planned from the CV source and workday.yaml
    picked = _dial_options(fields, profile) | {  # boxes: ticked
        i: [label] for i, label in consent_boxes(fields).items()
    }
    dial_pages = {fields[i].get("page") for i in _dial_selects(fields)}
    unread = [i for i in _dial_selects(fields) if not fields[i]["options"] and i in picked]
    split = _DIAL_PHONE.match(profile.identity.phone)
    links = _links(
        {
            i: fold(f["label"])
            for i, f in enumerate(fields)
            if f["type"] == "text" and i not in cleared and i not in flat and not _in_section(f)
        },
        profile,
    )
    actions: list[FillAction] = []

    def plan(
        index: int,
        kind: Literal["fill", "choose", "attach"],
        value: str | list[str],
        dial: int | None = None,
    ) -> None:
        label = fields[index]["label"]
        actions.append(FillAction(field=index, label=label, kind=kind, value=value, dial=dial))

    for index, field in enumerate(fields):
        kind = field["type"]
        both = asks_both(field) and (index in answers or index in cleared)
        if is_photo(field):
            if photo:
                plan(index, "attach", PHOTO)
            continue
        if kind == "file" and cv and ((cvs and index == cvs[0]) or both):
            plan(index, "attach", CV)  # first: a field holding the letter too has it next
        if index in cleared or _in_section(field) or index in flat:  # sections, flat blocks
            continue
        if index in picked:  # the country code's option, or a consent box's label
            plan(index, "choose", picked[index])
        elif index in answers:
            answer_kind, text = answers[index]
            if kind == "file" and answer_kind == COVER_LETTER:
                plan(index, "attach", COVER_LETTER)
            elif kind in ("text", "number", "textarea"):
                plan(index, "fill", text)
        elif kind in ("text", "textarea") and SOURCE_QUESTION.search(fold(field["label"])):
            if source:
                plan(index, "fill", source)
        elif kind in ("text", "number", "email", "phone") and (
            value := _identity(field, profile.identity, asks_first) or links.get(index)
        ):
            dial = None
            if split and value == profile.identity.phone and field.get("page") in dial_pages:
                value = split.group(2)  # the form has a field of its own for the country code
                dial = next((i for i in unread if fields[i].get("page") == field.get("page")), None)
            plan(index, "fill", value, dial)
    return actions


def _dial_selects(fields: list[dict[str, Any]]) -> list[int]:
    """The selects asking the phone's country code, on a page that has a phone field."""
    phones = [f for f in fields if f["type"] in ("text", "phone")
              and not _EXTENSION.search(fold(f["label"]))
              and (f["type"] == "phone" or _PHONE.search(fold(f["label"])))]  # fmt: skip
    phone_pages = {f.get("page") for f in phones}
    return [i for i, field in enumerate(fields)
            if field["type"] == "select" and _DIAL_SELECT.search(fold(field["label"]))
            and field.get("page") in phone_pages and not _in_section(field)]  # fmt: skip


def unlisted_choices(fields: list[dict[str, Any]]) -> set[int]:
    """The required selects and radios read with no option, a phone's country code apart."""
    dial = set(_dial_selects(fields))
    return {
        index
        for index, field in enumerate(fields)
        if field.get("required")
        and field["type"] in ("select", "radio")
        and not field.get("options")
    } - dial


def _dial_options(fields: list[dict[str, Any]], profile: Profile) -> dict[int, list[str]]:
    """For each country-code select, the one option holding the phone's code at a token
    boundary (+33, not +331); with no options read (the page fills them in later), the code and
    the country's name, for the extension to match at fill time. None when the profile's phone
    has no code or the options are not one match."""
    split = _DIAL_PHONE.match(profile.identity.phone)
    if split is None:
        return {}
    code = re.compile(rf"(?<![0-9]){re.escape(split.group(1))}(?![0-9])")
    asked = [split.group(1), *filter(None, [profile.identity.country])]
    picked: dict[int, list[str]] = {}
    for i in _dial_selects(fields):
        held = [o for o in fields[i]["options"] if code.search(o)]
        if not fields[i]["options"]:
            picked[i] = asked
        elif len(held) == 1:
            picked[i] = held
    return picked


def choice_fields(fields: list[dict[str, Any]], plan: list[dict[str, Any]]) -> list[int]:
    """The form's own choice fields with options, which the form_filler agent picks: those of
    an add-another section are planned from the CV source, a country code is planned by code (a
    "choose" action of the plan), and among the CVs a site keeps none is this application's."""
    planned = {action["field"] for action in plan if action["kind"] == "choose"}
    flat = flat_indices(fields)  # a level left unplanned is the candidate's, not a model's pick
    return [
        i
        for i, field in enumerate(fields)
        if field["type"] in CHOICES
        and field["options"]
        and not _in_section(field)
        and not lists_cvs(field)
        and i not in planned | flat
    ]


def _in_section(field: dict[str, Any]) -> bool:
    """A field of an add-another section the filling agent plans: a file is code's."""
    return bool(field.get("section")) and field["type"] != "file"


def listed_fields(fields: list[dict[str, Any]], rows: WorkdayRows) -> dict[int, FillAction]:
    """The action of workday.yaml's rows on each choice field outside a section, by its Workday
    label: the skills, and the first step's choices (site_rows)."""
    mine = rows.my_information
    values: list[tuple[re.Pattern[str], list[Labels | None]]] = [
              (_SKILLS, list(rows.skills)), (DEVICE, [mine.phone_device_type]),
              (SOURCE_QUESTION, [mine.how_did_you_hear]),
              (_DIAL_SELECT, [mine.phone_country_code])]  # fmt: skip
    listed: dict[int, FillAction] = {}
    for index, field in enumerate(fields):
        if field["type"] in CHOICES and not _in_section(field):
            label = workday_label(field)
            found = next((found for pattern, found in values if pattern.search(label)), None)
            if chosen := [row for row in found or [] if row]:
                value, more = site_rows(chosen, field["options"])
                value = site_device_type(label, value, field["options"])
                listed[index] = FillAction(
                    field=index, label=field["label"], kind="choose", value=value, alternatives=more
                )
    return listed
