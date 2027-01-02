"""The CV's title line (headline): the rules code holds it to (headline_problem), which CV
tailoring, « Corriger », the by-hand CV and Review all apply (applai.texts.cv_tailoring,
applai.texts.correct, applai.texts.cv_generate, applai.form.review_form). Review's prompt lists
the same refusals (REVIEW_RULE), and the title line its model suggests is checked by them
(suggested): Review never suggests one « Corriger » refuses."""

import re
from typing import Any

from applai.text import GENDER_MARKER

# A headline's characters at most (the prompt says so too): with the contract's suffix it holds
# on one line of the CV, which the CV's checks count (CvChecks.title_lines).
HEADLINE_MAX = 45
_BOTH_FORMS = re.compile(rf"{GENDER_MARKER.pattern}|\w\s*/\s*\w|·", re.IGNORECASE)
CONTRACT_WORD = re.compile(
    r"\b(?:stage|intern|internship|stagiaire|trainee|pfe|cdi|cdd|alternance|alternante?"
    r"|apprentie?|apprentice|apprenticeship|freelance)\b",
    re.IGNORECASE,
)
_IA_ENGLISH = re.compile(r"\bIA[\s\-]+(?:Engineer|Engineering|Developer|Builder)\b", re.IGNORECASE)
# Why headline_problem refuses a headline, in the order it checks; Review's prompt lists them.
HEADLINE_REFUSALS = (
    "empty",
    "holds a contract word",
    "holds the company's name",
    f"over {HEADLINE_MAX} characters",
    "holds two forms (H/F, (e), / or a middle dot)",
    "holds IA next to an English word",
)
# applai.texts.cv_tailoring.title_line_problem's, which only the rendered CV tells.
TITLE_TWO_LINES = "takes two lines on the CV's title line: shorten it"
# What the side panel words each refusal by (message.<code>).
HEADLINE_CODES = {
    "empty": "refused_headline_empty",
    "holds a contract word": "refused_headline_contract",
    "holds the company's name": "refused_headline_company",
    f"over {HEADLINE_MAX} characters": "refused_headline_long",
    "holds two forms (H/F, (e), / or a middle dot)": "refused_headline_two_forms",
    "holds IA next to an English word": "refused_headline_ia",
    TITLE_TWO_LINES: "refused_headline_two_lines",
}
SUGGESTED = "suggested_title"  # a Review problem's (applai.form.review.agent.PROBLEMS_SCHEMA)
REVIEW_RULE = f"""\
- the CV title line, without its contract's suffix, passes the rules code holds it to; code
  refuses one for each of these reasons:
  {"; ".join(HEADLINE_REFUSALS)}.
  A title line that left out or replaced what they refuse is right, never a problem:
  a "/" between two words becomes " & " ("Data/ML Analyst/Scientist" becomes "Data & ML
  Analyst & Scientist"). A problem with the title line may give {SUGGESTED}: the title line
  you suggest, without its contract's suffix, as the candidate types it to correct it; null
  otherwise. Never write a suggested title line in message;
"""


def headline_problem(headline: str, company: str) -> str | None:
    """Why a headline is refused, or None. company is the offer's."""
    name = re.escape(company.strip())
    broken = (
        not headline,
        CONTRACT_WORD.search(headline),
        name and re.search(rf"(?<!\w){name}(?!\w)", headline, re.IGNORECASE),
        len(headline) > HEADLINE_MAX,
        _BOTH_FORMS.search(headline),
        _IA_ENGLISH.search(headline),
    )
    return next((why for why, bad in zip(HEADLINE_REFUSALS, broken, strict=True) if bad), None)


def suggested(problems: list[dict[str, Any]], company: str) -> list[dict[str, Any]]:
    """Review's problems on the company's offer, each without its suggested title line: checked
    as « Corriger » checks one (headline_problem), refused, it is dropped and the message says
    why; accepted, the message shows it."""
    found: list[dict[str, Any]] = []
    for problem in problems:
        title = (problem.get(SUGGESTED) or "").strip()
        kept = {key: value for key, value in problem.items() if key != SUGGESTED}
        if why := title and headline_problem(title, company):
            kept["message"] += f" Titre suggéré écarté, « Corriger » le refuse : {why}."
        elif title:
            kept["message"] += f" Titre suggéré : « {title} »."
        found.append(kept)
    return found
