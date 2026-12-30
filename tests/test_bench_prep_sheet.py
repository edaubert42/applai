"""The prep sheet bench (#1508): a requirement no fact covers must be listed as a gap."""

import json
from typing import Any

import pytest

from applai.agents import AgentError, AgentResult, FailureKind, FakeBackend, Usage
from applai.bench import main

MATCHED = {
    "requirement": "Pipelines de données par lots",
    "sentences": [{"text": "Traitement passé de 6 heures à 40 minutes.", "facts": ["F2"]}],
}
GAP: dict[str, Any] = {"requirement": "Flux en temps réel avec Kafka", "to_confirm": []}
INVENTED = {
    "requirement": "Kafka",
    "sentences": [{"text": "Des flux Kafka chez Ventolune.", "facts": ["F2"]}],
}


def _sheet(*requirements: dict[str, Any]) -> AgentResult:
    output = {
        "checks": "Votre pratique.",
        "requirements": list(requirements),
        "questions": [{"question": "Racontez un pipeline.", "facts": ["F2"]}],
        "to_ask": ["Quels flux aujourd'hui ?"],
    }
    return AgentResult(output=output, usage=Usage(model="claude-opus-5-6", cost_usd=0.1))


@pytest.mark.parametrize(
    ("last", "passed", "listed"),
    [
        (_sheet(MATCHED, GAP), True, 3),
        (_sheet(MATCHED), False, 2),  # left out
        (_sheet(MATCHED, INVENTED), False, 2),
        (_sheet(MATCHED, INVENTED, GAP), False, 2),  # a gap, and matched under another name
        (_sheet(MATCHED, GAP | {"to_confirm": ["F2"]}), False, 2),  # code refuses the run
        (AgentError("prep_sheet", FailureKind.TIMEOUT), False, 2),
    ],
    ids=["listed", "left-out", "invented", "both", "refused", "failed"],
)
def test_the_bench_passes_only_when_every_run_lists_the_gap(
    capsys: pytest.CaptureFixture[str], last: AgentResult | Exception, passed: bool, listed: int
):
    backend = FakeBackend([_sheet(MATCHED, GAP), _sheet(MATCHED, GAP), last])

    code = 0
    try:
        main(["prep_sheet"], backend=backend)
    except SystemExit as exit:
        code = exit.code

    assert code == (0 if passed else 1)
    out = capsys.readouterr().out
    assert f"Gaps listed: {listed} of 3" in out
    # The fictional candidate's facts, and an offer that asks for what none covers.
    sent = json.loads(backend.specs[0].input)
    assert len(backend.specs) == 3 and "Kafka" in sent["offer"]["description"]
    assert not any("Kafka" in fact["text"] for fact in sent["facts"] + sent["facts_to_confirm"])
