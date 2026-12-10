"""The Triage bench: recall on the offers the candidate wanted, precision and cost.

A bench case is one offer, as a YAML file, with the candidate's expected decision (accept or
decline) and, optionally, the trap it covers and the summary of the offer's page (location,
contract, salary, work_mode, years_required), sent to Triage as for a real offer, and what
Triage must read from it (reads: years_required, seniority, contract), which screening
decides on. The Triage agent runs RUNS times on each case; a run that fails counts as score 0
and the bench goes on. The offer is proposed when its median score is at least the threshold,
review_min_score unless --min-score overrides it. A case reads right when most of its runs
read every field of its reads; the report counts them, and recall alone passes the bench.

Recall is the share of wanted offers that are proposed, and the bench fails under
RECALL_THRESHOLD, or when no case is wanted, as it then measures nothing; precision is the
share of proposed offers that are wanted; cost is what every successful run cost, at API list
price.

The public bench reads the demo candidate and bench/triage/ in this repository. The private
bench reads the candidate's data directory and prints only totals: no title, company, text
or file name of a case, which are the candidate's (ADR 0001).
"""

import json
import os
import re
import statistics
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from applai.agents import AgentError, AgentRunner, Backend
from applai.offers.triage import SUMMARY_FIELDS, TRIAGE_MODEL, triage_spec
from applai.profile import DATA_DIR_VARIABLE, Profile, load_profile
from applai.settings import review_min_score

RUNS = 3
RECALL_THRESHOLD = 0.9
_REPOSITORY = Path(__file__).resolve().parents[3]
DEMO_DIR = _REPOSITORY / "demo" / "candidate"
PUBLIC_CASES = _REPOSITORY / "bench" / "triage"
PRIVATE_CASES = Path("bench") / "triage"  # in the data directory
RESULTS_FILE = _REPOSITORY / "bench" / "results" / "triage.json"
_MODEL_NAME = re.compile(r"^[a-z0-9][a-z0-9._\[\]-]*$")


class BenchError(Exception):
    """A bench that cannot run. For a private case, the message names only its position."""


class Expected(StrEnum):
    ACCEPT = "accept"
    DECLINE = "decline"


_Text = Annotated[str, Field(min_length=1)]


class Reads(BaseModel):
    """What Triage must read from a case: only the fields the case writes are checked."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    years_required: Annotated[int, Field(ge=0)] | None = None
    seniority: Literal["senior", "confirmed", "junior"] | None = None  # triage.SENIORITIES
    # triage.CARD_CONTRACTS
    contract: Literal["cdi", "cdd", "stage", "alternance", "freelance"] | None = None

    def right(self, card: Mapping[str, Any]) -> bool:
        return all(card[name] == getattr(self, name) for name in self.model_fields_set)


class BenchCase(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    title: _Text
    company: _Text
    description: _Text
    expected: Expected
    trap: _Text | None = None
    # The summary of the offer's page, sent to Triage as for a real offer (SUMMARY_FIELDS).
    location: _Text | None = None
    contract: _Text | None = None
    salary: _Text | None = None
    work_mode: Literal["remote", "hybrid", "onsite"] | None = None
    years_required: Annotated[int, Field(ge=0)] | None = None
    reads: Reads | None = None


@dataclass(frozen=True)
class CaseResult:
    case: BenchCase
    scores: tuple[int | None, ...]  # one per run, None for a run that failed
    cost_usd: float
    read_right: int = 0  # the runs that read every field of the case's reads

    @property
    def median(self) -> int:
        return statistics.median_low(score or 0 for score in self.scores)

    @property
    def reads_right(self) -> bool:
        """Whether most runs read right; a run that failed reads nothing."""
        return 2 * self.read_right > RUNS

    @property
    def wanted(self) -> bool:
        return self.case.expected == Expected.ACCEPT


class TriageResult(BaseModel):
    """Measured totals of one public Triage bench run for one model."""

    model_config = ConfigDict(extra="forbid")

    cases: int
    runs: int
    recall: float
    precision: float | None
    cost_per_offer_usd: float
    date: str


class TriageBenchEntry(TriageResult):
    model: str


class BenchResults(BaseModel):
    recall_threshold: float
    triage: list[TriageBenchEntry]


_TRIAGE_RESULTS = TypeAdapter(dict[str, TriageResult])


def read_triage_results(path: Path = RESULTS_FILE) -> dict[str, TriageResult]:
    """Read recorded public Triage bench entries by model, or {} when no file exists yet."""
    try:
        return _TRIAGE_RESULTS.validate_json(path.read_bytes())
    except FileNotFoundError:
        return {}
    except (OSError, ValidationError):
        raise BenchError(f"{path.name}: cannot be read") from None


def bench_results(path: Path | None = None) -> BenchResults:
    """Public bench entries and thresholds for GET /api/bench."""
    entries = read_triage_results(RESULTS_FILE if path is None else path)
    return BenchResults(
        recall_threshold=RECALL_THRESHOLD,
        triage=[
            TriageBenchEntry(model=model, **entry.model_dump())
            for model, entry in sorted(entries.items())
        ],
    )


def _write_triage_result(path: Path, model: str, entry: TriageResult) -> None:
    entries = read_triage_results(path)
    entries[model] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    dumped = {name: item.model_dump(mode="json") for name, item in entries.items()}
    written = path.with_name(f"{path.name}.tmp")
    text = json.dumps(dumped, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    written.write_text(text, encoding="utf-8")
    written.replace(path)


def run_triage_bench(
    backend: Backend, *, private: bool, min_score: int | None, model: str | None = None
) -> bool:
    """Run the bench, print its report, write public measurable totals, and say if it passed."""
    chosen = TRIAGE_MODEL if model is None else model
    if not _MODEL_NAME.fullmatch(chosen):
        raise BenchError(f"invalid model: {chosen}")
    data_dir = _private_data_dir() if private else DEMO_DIR
    profile = load_profile(data_dir)
    cases = load_cases(data_dir / PRIVATE_CASES if private else PUBLIC_CASES, private=private)
    threshold = review_min_score(data_dir) if min_score is None else min_score
    runner = AgentRunner(backend)
    results = [_run_case(runner, case, profile, chosen) for case in cases]
    totals = _Totals.of(results, threshold)
    print("\n".join(_report(results, threshold, totals, chosen, private=private)))
    if not private and totals.measurable:
        assert totals.recall is not None
        _write_triage_result(
            RESULTS_FILE,
            chosen,
            TriageResult(
                cases=totals.cases,
                runs=totals.runs,
                recall=round(totals.recall, 6),
                precision=None if totals.precision is None else round(totals.precision, 6),
                cost_per_offer_usd=round(totals.cost_usd / totals.successful_runs, 6),
                date=datetime.now(UTC).date().isoformat(),
            ),
        )
    return totals.passed


def _private_data_dir() -> Path:
    data_dir = os.environ.get(DATA_DIR_VARIABLE)
    if not data_dir:
        raise BenchError(f"{DATA_DIR_VARIABLE} is not set: --private reads its bench cases")
    return Path(data_dir)


def load_cases(directory: Path, *, private: bool) -> list[BenchCase]:
    """The cases of a directory, in file-name order."""
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        where = f"${DATA_DIR_VARIABLE}/{PRIVATE_CASES}" if private else str(directory)
        raise BenchError(f"no bench case in {where}")
    return [
        _load_case(path, f"case {position}" if private else path.name)
        for position, path in enumerate(paths, 1)
    ]


def _load_case(path: Path, name: str) -> BenchCase:
    try:
        content = yaml.safe_load(path.read_bytes())
    except OSError:
        problem = "cannot be read"
    except yaml.YAMLError:
        problem = "not valid YAML"
    else:
        try:
            return BenchCase.model_validate(content)
        except ValidationError as error:
            # The field names only: pydantic's messages may quote the case.
            fields = sorted(
                "an unknown field" if detail["type"] == "extra_forbidden" else str(detail["loc"][0])
                for detail in error.errors()
                if detail["loc"]
            )
            problem = f"refused ({', '.join(fields) or 'not a mapping of fields'})"
    # Raised outside the except clauses, so nothing that quotes the case is chained to it.
    raise BenchError(f"{name}: {problem}")


def _run_case(runner: AgentRunner, case: BenchCase, profile: Profile, model: str) -> CaseResult:
    summary = case.model_dump(include=set(SUMMARY_FIELDS))
    spec = triage_spec(case.title, case.company, case.description, profile, summary, model=model)
    scores: list[int | None] = []
    cost = 0.0
    read_right = 0
    for _ in range(RUNS):
        try:
            result = runner.run_agent(spec)
        except AgentError:
            scores.append(None)
            continue
        scores.append(int(result.output["score"]))
        cost += result.usage.cost_usd
        read_right += case.reads is not None and case.reads.right(result.output)
    return CaseResult(case=case, scores=tuple(scores), cost_usd=cost, read_right=read_right)


@dataclass(frozen=True)
class _Totals:
    cases: int
    wanted: int
    proposed: int
    wanted_proposed: int
    runs: int
    failed: int
    cost_usd: float
    read: int  # the cases that check reads
    read_right: int  # those read right in most of their runs

    @classmethod
    def of(cls, results: list[CaseResult], threshold: int) -> "_Totals":
        proposed = [result for result in results if result.median >= threshold]
        read = [result for result in results if result.case.reads is not None]
        return cls(
            cases=len(results),
            wanted=sum(result.wanted for result in results),
            proposed=len(proposed),
            wanted_proposed=sum(result.wanted for result in proposed),
            runs=sum(len(result.scores) for result in results),
            failed=sum(score is None for result in results for score in result.scores),
            cost_usd=sum(result.cost_usd for result in results),
            read=len(read),
            read_right=sum(result.reads_right for result in read),
        )

    @property
    def successful_runs(self) -> int:
        return self.runs - self.failed

    @property
    def recall(self) -> float | None:
        return self.wanted_proposed / self.wanted if self.wanted else None

    @property
    def precision(self) -> float | None:
        return self.wanted_proposed / self.proposed if self.proposed else None

    @property
    def measurable(self) -> bool:
        return self.successful_runs > 0 and self.recall is not None

    @property
    def passed(self) -> bool:
        return self.measurable and self.recall is not None and self.recall >= RECALL_THRESHOLD


def _share(value: float | None, digits: int = 1) -> str:
    return "n/a" if value is None else f"{value * 100:.{digits}f} %"


def _cell(text: str) -> str:
    return " ".join(text.split()).replace("|", "\\|")


def _report(
    results: list[CaseResult], threshold: int, totals: _Totals, model: str, *, private: bool
) -> list[str]:
    lines = ["## Triage bench" + (" (private)" if private else ""), ""]
    if not private:
        runs = " | ".join(f"Run {run}" for run in range(1, RUNS + 1))
        lines += [
            f"| Offer | Company | Expected | {runs} | Median | Proposed | Reads |",
            "|---|---|---|" + "---:|" * (RUNS + 1) + "---|---:|",
        ]
        for result in results:
            scores = " | ".join("failed" if s is None else str(s) for s in result.scores)
            proposed = "yes" if result.median >= threshold else "no"
            reads = "-" if result.case.reads is None else f"{result.read_right}/{RUNS}"
            lines.append(
                f"| {_cell(result.case.title)} | {_cell(result.case.company)}"
                f" | {result.case.expected} | {scores} | {result.median} | {proposed}"
                f" | {reads} |"
            )
        lines.append("")
    per_case = totals.cost_usd / totals.cases
    recall_threshold = _share(RECALL_THRESHOLD, digits=0)
    lines += [
        f"- Recall: {_share(totals.recall)} ({totals.wanted_proposed} of {totals.wanted}"
        f" wanted offers proposed), threshold {recall_threshold}",
        f"- Precision: {_share(totals.precision)} ({totals.wanted_proposed} of"
        f" {totals.proposed} proposed offers wanted)",
        f"- Cost: ${totals.cost_usd:.4f} in all, ${per_case:.4f} per case",
        f"- Reads: {totals.read_right} of {totals.read} cases read right in most of their runs"
        " (years required, seniority, contract)",
        f"- Runs: {totals.runs}, {totals.failed} failed (each counted as score 0)",
        f"- Cases: {totals.cases}, proposed from a median score of {threshold}"
        f" over {RUNS} runs, model {model}",
        "",
        "Passed." if totals.passed else f"Failed: recall is under {recall_threshold}.",
    ]
    return lines
