"""Filling: the figure a salary field that only takes a number gets (a field of type number);
consent_boxes, the required consent boxes the plan ticks.

A number field the salary base question asks (applai.texts.drafting_base.asks_figure), outside
an add-another section, gets a yearly figure in digits alone; any other number field is a short
field, as a text one. When the offer's salary or its
description gives a yearly range in euros, the figure is the profile's targets.salary.minimum
when it is inside, else the range's top; with no range, it is targets.salary.announced. Without
that key the field gets no action: it stays empty, and Review blocks it when it is required
(applai.form.review_form). A text field keeps the base answer's sentence (applai.texts.drafting).
"""

import re
from typing import Any

from applai.models import Offer
from applai.profile import Salary
from applai.text import fold
from applai.texts.drafting_base import asks_figure

_CONSENT = re.compile(
    r"\b(privacy|confidentialite|donnees personnelles|personal data|rgpd|gdpr"
    r"|mes donnees|traitees|processed)\b"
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
    found = _yearly_range(f"{offer.salary or ''}\n{offer.description or ''}") if asked else None
    if found is None:
        figure = salary.announced
    else:  # the minimum when inside the range, else its top
        figure = salary.minimum if found[0] <= salary.minimum <= found[1] else found[1]
    return {} if figure is None or not asked else {i: str(figure) for i in asked}


def consent_boxes(fields: list[dict[str, Any]]) -> dict[int, str]:
    """Each required consent box of fields, by its index, with the label that ticks it (#1015).

    A checkbox with no options, required, whose label consents to the privacy policy or to the
    use of personal data (privacy, confidentialité, données personnelles, personal data, RGPD,
    GDPR), or to the candidate's data being processed (mes données, traitées, processed; #1071,
    a box without « personnelles »): the plan ticks it with its own label
    (applai.form.filling.by_code), and final validation shows it among the filled fields. An
    optional box (a talent pool, a newsletter) is never ticked, nor any other required lone box:
    Review blocks that one while the page shows it empty."""
    return {
        index: field["label"]
        for index, field in enumerate(fields)
        if field["type"] == "checkbox"
        and not field["options"]
        and field.get("required")
        and _CONSENT.search(fold(field["label"]))
    }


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
