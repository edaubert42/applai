"""A job page, its score card and the extension's headers, for the extension's offer tests."""

import json
from datetime import datetime
from zoneinfo import ZoneInfo

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))


EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"


EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}


POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "description": "<p>Givre Énergie mesure ses réseaux de chaleur. Python et SQL.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Givre Énergie"},
    "jobLocation": {"@type": "Place", "address": {"addressLocality": "Paris"}},
    "employmentType": "FULL_TIME",
    "baseSalary": {"currency": "EUR", "value": {"minValue": 45000, "maxValue": 52000}},
}


PAGE = f'<script type="application/ld+json">{json.dumps(POSTING)}</script>'


CARD = {
    "score": 78,
    "tags": {tag: {"text": "Non précisé", "verdict": "?"}
             for tag in ("location", "work_mode", "contract", "experience", "salary")},
    "about": "Givre Énergie mesure ses réseaux de chaleur.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": [{"text": "Data engineering", "topic": "job"}],
    "cons": [],
    "fixed_term_months": None, "work_mode": None, "years_required": None, "contract": "cdi",
    "seniority": None, "hands_on": None, "sells": None, "trains": None, "ai_core": None,
}  # fmt: skip
