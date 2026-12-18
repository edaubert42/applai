"""A required consent box of the recruitment process, ticked by the fill plan (#1015).

A checkbox with no options, required, whose label consents to the privacy policy or to the use
of personal data (privacy, confidentialité, données personnelles, personal data, RGPD, GDPR), or
to the candidate's data being processed for the application (mes données, traitées, processed;
#1071, a box without « personnelles »): the plan ticks it with its own label
(applai.form.filling.by_code), and final validation shows it among the filled fields, where the
candidate's validation covers it. An optional box (a talent pool, a newsletter) is never ticked,
nor any other required lone box: Review blocks that one while the page shows it empty, as it
blocks a consent box the page would not tick.
"""

import re
from typing import Any

from applai.text import fold

_CONSENT = re.compile(
    r"\b(privacy|confidentialite|donnees personnelles|personal data|rgpd|gdpr"
    r"|mes donnees|traitees|processed)\b"
)


def consent_boxes(fields: list[dict[str, Any]]) -> dict[int, str]:
    """Each required consent box of fields, by its index, with the label that ticks it."""
    return {
        index: field["label"]
        for index, field in enumerate(fields)
        if field["type"] == "checkbox"
        and not field["options"]
        and field.get("required")
        and _CONSENT.search(fold(field["label"]))
    }
