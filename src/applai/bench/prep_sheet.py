"""The prep sheet bench: a requirement no fact of the demo candidate covers is listed as a gap.

Each case of bench/prep_sheet/ holds an offer, the kind of the round and the gaps its sheet must
list, each as words of which the requirement holds one. A case runs RUNS times; a run lists a gap
when one of its gaps holds such a word and no matched requirement does. A run code refuses
(applai.texts.prep_sheet.sheet_problem) or that fails lists none, and the bench fails when a run
misses one.
"""

from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from applai.agents import AgentError, AgentRunner, AgentSpec, Backend
from applai.bench.drafting import RUNS
from applai.bench.triage import DEMO_DIR, BenchError
from applai.profile import Profile, load_profile
from applai.text import has_words
from applai.texts.draft.agent import DRAFTING_MODEL
from applai.texts.prep_sheet import sheet_problem, sheet_spec

PUBLIC_CASES = Path(__file__).resolve().parents[3] / "bench" / "prep_sheet"

_Text = Annotated[str, Field(min_length=1)]


class SheetCase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: _Text
    company: _Text
    description: _Text
    kind: _Text
    gaps: Annotated[list[Annotated[list[_Text], Field(min_length=1)]], Field(min_length=1)]
    trap: _Text | None = None


def run_prep_sheet_bench(backend: Backend) -> bool:
    """Run the public bench, print its report and say whether it passed."""
    profile, runner = load_profile(DEMO_DIR), AgentRunner(backend)
    listed = expected = 0
    cost, problems = 0.0, list[str]()
    for path in sorted(PUBLIC_CASES.glob("*.yaml")):
        try:
            case = SheetCase.model_validate(yaml.safe_load(path.read_bytes()))
        except (OSError, yaml.YAMLError, ValidationError):
            raise BenchError(f"{path.name}: refused") from None
        for _ in range(RUNS):
            expected += len(case.gaps)
            try:
                result = runner.run_agent(_spec(case, profile))
            except AgentError as error:
                problems.append(f"{path.stem}: {error}")
                continue
            cost += result.usage.cost_usd
            if problem := sheet_problem(result.output, profile):
                problems.append(f"{path.stem}: {problem}")
                continue
            listed += sum(_lists(result.output["requirements"], words) for words in case.gaps)
    if not expected:
        raise BenchError(f"no bench case in {PUBLIC_CASES}")
    passed = listed == expected
    print(f"## Prep sheet bench\n\n- Gaps listed: {listed} of {expected}, threshold all")
    print("\n".join(f"- Refused or failed: {problem}" for problem in problems))
    print(f"- Cost: ${cost:.4f} ({DRAFTING_MODEL})\n\n{'Passed' if passed else 'Failed'}.")
    return passed


def _spec(case: SheetCase, profile: Profile) -> AgentSpec:
    offer: dict[str, str | None] = {
        "title": case.title,
        "company": case.company,
        "description": case.description,
    }
    return sheet_spec(offer, {"kind": case.kind}, {"texts_sent": []}, [], profile)


def _lists(requirements: list[dict[str, Any]], words: list[str]) -> bool:
    """Whether a requirement holding one of the words is a gap, and none is matched."""
    named = [r for r in requirements if any(has_words(r["requirement"], word) for word in words)]
    return bool(named) and all("to_confirm" in requirement for requirement in named)
