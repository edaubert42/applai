import json
import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient

from applai.agents import AgentError, AgentResult, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.bench import main
from applai.bench import triage as triage_bench
from applai.offers.triage import TRIAGE_MODEL

ROOT = Path(__file__).parents[1]
DEMO_DIR = ROOT / "demo" / "candidate"
PUBLIC_CASES = ROOT / "bench" / "triage"
WORKFLOW = ROOT / ".github" / "bench.yml"
DEFAULT_RESULTS_FILE = triage_bench.RESULTS_FILE
FAILED = "failed"  # a run whose card is outside the schema, so run_agent refuses it

CARD: dict[str, Any] = {
    "tags": {
        "location": {"text": "Lyon 7e", "verdict": "+"},
        "work_mode": {"text": "Hybride", "verdict": "+"},
        "contract": {"text": "CDI", "verdict": "+"},
        "experience": {"text": "3 ans", "verdict": "+"},
        "salary": {"text": "Non précisé", "verdict": "?"},
    },
    "about": "Une entreprise lyonnaise.",
    "mission": ["Construire les pipelines", "Écrire du SQL"],
    "pros": [{"text": "Data engineering", "topic": "job"}],
    "cons": [],
    "fixed_term_months": None,
    "work_mode": None,
    "years_required": None,
    "contract": "cdi",
    "seniority": None,
    "hands_on": None,
    "sells": None,
    "trains": None,
    "ai_core": None,
}

type Run = int | str  # a score, or FAILED


def _result(run: Run, cost: float = 0.01, **read: object) -> AgentResult:
    score = 120 if run == FAILED else run
    usage = Usage(model=TRIAGE_MODEL, cost_usd=cost)
    return AgentResult(output=CARD | read | {"score": score}, usage=usage)


@pytest.fixture(autouse=True)
def results_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "results" / "triage.json"
    monkeypatch.setattr(triage_bench, "RESULTS_FILE", path)
    return path


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A data directory with the demo profile and no case yet, named by APPLAI_DATA_DIR."""
    directory = tmp_path / "data"
    (directory / "bench" / "triage").mkdir(parents=True)
    write_profile_without_cv_sources(directory)
    monkeypatch.setenv("APPLAI_DATA_DIR", str(directory))
    return directory


def _case(data_dir: Path, name: str, expected: str, **fields: object) -> None:
    case = {
        "title": fields.get("title", f"Data engineer {name}"),
        "company": fields.get("company", f"Entreprise {name}"),
        "description": fields.get("description", f"Offre {name}, à Lyon, en CDI."),
        "expected": expected,
    } | fields
    path = data_dir / "bench" / "triage" / f"{name}.yaml"
    path.write_text(yaml.safe_dump(case, allow_unicode=True), encoding="utf-8")


def _bench(capsys: pytest.CaptureFixture[str], backend: FakeBackend, *argv: str) -> tuple[int, str]:
    """Run the Triage bench; its exit code and everything it printed."""
    try:
        main(["triage", *argv], backend=backend)
        code = 0
    except SystemExit as exit:
        code = exit.code if isinstance(exit.code, int) else 1
        if isinstance(exit.code, str):
            print(exit.code)
    out, err = capsys.readouterr()
    return code, out + err


def _titles(backend: FakeBackend) -> list[str]:
    return [json.loads(spec.input)["offer"]["title"] for spec in backend.specs]


def test_recall_precision_and_cost_match_a_hand_count(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    _case(data_dir, "a", "accept")  # wanted, proposed
    _case(data_dir, "b", "accept")  # wanted, missed
    _case(data_dir, "c", "decline")  # not wanted, proposed
    _case(data_dir, "d", "decline")  # not wanted, set aside
    runs = [(80, 0.01), (80, 0.01), (80, 0.01)]
    runs += [(10, 0.02), (20, 0.02), (30, 0.02)]
    runs += [(60, 0.005), (70, 0.005), (90, 0.005)]
    runs += [(0, 0.001), (5, 0.001), (10, 0.001)]
    backend = FakeBackend([_result(score, cost) for score, cost in runs])

    code, out = _bench(capsys, backend, "--private")

    assert "Recall: 50.0 % (1 of 2 wanted offers proposed)" in out
    assert "Precision: 50.0 % (1 of 2 proposed offers wanted)" in out
    # 3 * 0.01 + 3 * 0.02 + 3 * 0.005 + 3 * 0.001 = 0.108, over 4 cases
    assert "Cost: $0.1080 in all, $0.0270 per case" in out
    assert code == 1  # recall under 90 %


def test_each_case_runs_3_times_and_is_proposed_on_its_median_score(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    # Every case is wanted: recall counts the ones proposed.
    _case(data_dir, "a", "accept")  # max and mean pass, median 20 does not
    _case(data_dir, "b", "accept")  # mean fails, median 41 passes
    _case(data_dir, "c", "accept")  # one failed run, median 50 passes
    _case(data_dir, "d", "accept")  # two failed runs count as 0, median 0
    runs: list[Run] = [100, 10, 20, 0, 41, 41, FAILED, 50, 60, FAILED, FAILED, 90]
    backend = FakeBackend([_result(run) for run in runs])

    code, out = _bench(capsys, backend, "--private")

    assert _titles(backend) == [f"Data engineer {name}" for name in "abcd" for _ in range(3)]
    assert "Recall: 50.0 % (2 of 4 wanted offers proposed)" in out
    assert "Precision: 100.0 % (2 of 2 proposed offers wanted)" in out
    assert "Runs: 12, 3 failed" in out
    assert code == 1


def test_a_case_sends_its_page_fields_to_triage_as_a_real_offer_does(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    _case(data_dir, "a", "accept", location="Lyon", salary="40000 EUR per year")
    _case(data_dir, "b", "accept")
    backend = FakeBackend([_result(80)] * 6)

    _bench(capsys, backend, "--private")

    offers = [json.loads(spec.input)["offer"] for spec in backend.specs]
    assert (offers[0]["location"], offers[0]["salary"]) == ("Lyon", "40000 EUR per year")
    assert set(offers[3]) == {"title", "company", "description"}


def test_a_case_reads_its_years_and_seniority_right_when_most_of_its_runs_do(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    _case(data_dir, "a", "decline", reads={"years_required": 5, "seniority": "senior"})
    _case(data_dir, "b", "accept", reads={"seniority": None})
    _case(data_dir, "c", "accept")  # checks no read
    runs = [_result(10, years_required=5, seniority="senior")] * 2
    runs += [_result(10, years_required=1, seniority="senior")]  # a: 2 of 3 right
    runs += [_result(80), _result(80, seniority="senior"), _result(FAILED)]  # b: 1 of 3
    runs += [_result(80, years_required=4)] * 3

    code, out = _bench(capsys, FakeBackend(runs), "--private")

    assert "Reads: 1 of 2 cases read right in most of their runs" in out
    assert code == 0  # wrong reads are reported: the bench passes on its recall


def test_a_case_whose_reads_are_outside_the_cards_words_is_refused(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    _case(data_dir, "a", "accept", reads={"seniority": "expert"})

    code, out = _bench(capsys, FakeBackend([]), "--private")

    assert (code, "case 1: refused (reads)" in out) == (1, True)


def test_the_threshold_comes_from_the_settings_and_min_score_overrides_it(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    _case(data_dir, "a", "accept")

    def recall(*argv: str) -> str:
        _, out = _bench(capsys, FakeBackend([_result(50)] * 3), "--private", *argv)
        [line] = [line for line in out.splitlines() if "Recall:" in line]
        return line

    assert "Recall: 100.0 %" in recall()  # 50 passes the default, 40
    (data_dir / "settings.yaml").write_text("review_min_score: 60\n")
    assert "Recall: 0.0 %" in recall()
    assert "Recall: 100.0 %" in recall("--min-score", "45")


def test_private_output_holds_no_title_company_or_text_of_a_case(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    _case(
        data_dir,
        "zephyrine-cartographie",
        "accept",
        title="Ingénieur données Zéphyrine",
        company="Zéphyrine Cartographie",
        description="Zéphyrine Cartographie dessine des cartes marines. Poste à Lyon.",
    )
    _case(data_dir, "quenouille", "decline")
    # In file-name order: quenouille, then zephyrine-cartographie.
    backend = FakeBackend([_result(run) for run in [10, 10, 10, FAILED, 80, 80]])

    code, out = _bench(capsys, backend, "--private")

    assert (code, "Recall: 100.0 %" in out) == (0, True)
    assert not re.search("z[eé]phyrine|cartes marines|quenouille", out, re.IGNORECASE)

    # A case the bench refuses is named by its position, not by its file.
    (data_dir / "bench" / "triage" / "quenouille.yaml").write_text("title: Zéphyrine\n")
    code, out = _bench(capsys, FakeBackend([]), "--private")
    assert (code, "case 1: refused" in out) == (1, True)
    assert not re.search("z[eé]phyrine|quenouille", out, re.IGNORECASE)


def test_the_public_bench_reports_each_case_of_the_demo_candidate(
    capsys: pytest.CaptureFixture[str],
):
    cases = [yaml.safe_load(path.read_text()) for path in sorted(PUBLIC_CASES.glob("*.yaml"))]
    traps = {case.get("trap") for case in cases}
    assert len(cases) >= 25
    assert {"senior in the text", "stretch location", "fully remote"} <= traps
    assert {"staff augmentation", "pre-sales", "missing salary"} <= traps
    # #107: the place or the salary only in the page's summary, never in the description.
    summary_only = [case for case in cases if {"location", "salary"} & set(case)]
    assert [(case.get("location"), case["expected"]) for case in summary_only] == [
        ("Lyon", "accept"),
        ("Bordeaux", "decline"),
        (None, "decline"),
    ]
    for case in summary_only:
        place_or_salary = case.get("location") or case["salary"]
        assert place_or_salary.split()[0] not in case["description"]
    wanted = sum(case["expected"] == "accept" for case in cases)
    assert 0 < wanted < len(cases)
    backend = FakeBackend([_result(80)] * (3 * len(cases)))

    code, out = _bench(capsys, backend)

    assert code == 0
    for case in cases:
        assert f"| {case['title']} | {case['company']} | {case['expected']} |" in out
        # The fake reads no years, no seniority and a CDI: right only where the case expects it.
        reads = case.get("reads")
        right = "-" if reads is None else "3/3" if CARD | reads == CARD else "0/3"
        assert re.search(rf"\| {re.escape(case['title'])} \|.*\| yes \| {right} \|", out)
    assert out.count("| 80 | 80 | 80 | 80 | yes |") == len(cases)
    assert f"Recall: 100.0 % ({wanted} of {wanted} wanted offers proposed)" in out


def test_public_cases_check_the_years_and_the_seniority_triage_reads():
    cases = [yaml.safe_load(path.read_text()) for path in sorted(PUBLIC_CASES.glob("*.yaml"))]
    reads = [case["reads"] for case in cases if "reads" in case]
    # #727: « Senior (5 à 10 ans) », « 2 à 5 ans … hors stages », « 4 ans en CDI et plus ».
    assert {5, 2, 4} <= {read.get("years_required") for read in reads}
    assert [case["years_required"] for case in cases if "senior (5 à 10 ans)" in
            case["description"].lower()] == [1]  # fmt: skip  # the page's 1 year loses
    assert {"senior", "confirmed", "junior", None} <= {
        read["seniority"] for read in reads if "seniority" in read
    }
    [colleague] = [case for case in cases if case.get("trap") == "senior colleague"]
    assert colleague["reads"]["seniority"] is None


def test_public_cases_check_that_an_offer_silent_on_its_contract_is_read_as_a_cdi():
    cases = [yaml.safe_load(path.read_text()) for path in sorted(PUBLIC_CASES.glob("*.yaml"))]
    read = {case["description"]: case["reads"]["contract"]
            for case in cases if "contract" in case.get("reads", {})}  # fmt: skip
    assert sorted(read.values()) == ["alternance", "cdd", "cdi", "cdi", "stage"]
    written = {"cdd": "CDD de 6 mois", "stage": "stage", "alternance": "alternance"}
    for description, contract in read.items():
        if contract == "cdi":  # « Temps plein » or nothing: no contract is written
            assert not re.search(r"\b(cdi|cdd|stage|alternance|freelance)\b", description, re.I)
        else:
            assert written[contract] in description
    assert sum("Temps plein" in description for description in read) == 1


def test_a_case_reads_its_contract_right_when_most_of_its_runs_do(
    data_dir: Path, capsys: pytest.CaptureFixture[str]
):
    _case(data_dir, "a", "accept", reads={"contract": "cdi"})
    _case(data_dir, "b", "decline", reads={"contract": "stage"})
    runs = [_result(80)] * 3  # a: the fake reads a CDI, 3 of 3
    runs += [_result(10)] * 2 + [_result(10, contract="stage")]  # b: 1 of 3

    code, out = _bench(capsys, FakeBackend(runs), "--private")

    assert "Reads: 1 of 2 cases read right in most of their runs" in out
    assert "(years required, seniority, contract)" in out
    assert code == 0


def test_a_workflow_started_by_hand_runs_the_public_bench_into_the_job_summary():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    # PyYAML reads the key `on` as True.
    assert set(workflow[True]) == {"workflow_dispatch"}
    steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
    for step in steps:
        if "uses" in step:
            assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", step["uses"]), step["uses"]
    [bench] = [step for step in steps if "applai.bench triage" in step.get("run", "")]
    assert "--private" not in bench["run"]
    assert '"$GITHUB_STEP_SUMMARY"' in bench["run"]
    assert bench["shell"] == "bash"  # with pipefail: the step fails when the bench does
    assert bench["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}"


def _public_cases(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *expected: str) -> None:
    cases = tmp_path / "public-cases"
    cases.mkdir(exist_ok=True)
    for path in cases.glob("*.yaml"):
        path.unlink()
    for i, label in enumerate(expected, 1):
        case = {"title": f"Dev {i}", "company": f"Co {i}", "description": f"Offre {i}",
                "expected": label}  # fmt: skip
        (cases / f"{i:02d}.yaml").write_text(yaml.safe_dump(case), encoding="utf-8")
    monkeypatch.setattr(triage_bench, "PUBLIC_CASES", cases)


def _entry(
    recall: float = 0.91, precision: float | None = 0.85, cost: float = 0.002
) -> dict[str, Any]:
    return {"cases": 34, "runs": 102, "recall": recall, "precision": precision,
            "cost_per_offer_usd": cost, "date": "2026-11-30"}  # fmt: skip


def test_model_flag_changes_the_agent_model_and_the_report(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    results_file: Path,
):  # fmt: skip
    assert DEFAULT_RESULTS_FILE == ROOT / "bench" / "results" / "triage.json"
    _public_cases(tmp_path, monkeypatch, "accept", "decline")
    default_backend = FakeBackend([_result(80)] * 3 + [_result(10)] * 3)
    code, out = _bench(capsys, default_backend)
    assert code == 0 and {s.model for s in default_backend.specs} == {TRIAGE_MODEL}
    assert f"model {TRIAGE_MODEL}" in out

    sonnet = "claude-sonnet-5-5"
    sonnet_backend = FakeBackend([_result(80, 0.015)] * 3 + [_result(80, 0.015)] * 3)
    code, out = _bench(capsys, sonnet_backend, "--model", sonnet)
    assert code == 0 and {s.model for s in sonnet_backend.specs} == {sonnet}
    assert f"model {sonnet}" in out

    saved = json.loads(results_file.read_text(encoding="utf-8"))
    assert set(saved) == {TRIAGE_MODEL, sonnet}
    assert (saved[sonnet]["cases"], saved[sonnet]["runs"]) == (2, 6)
    assert saved[sonnet]["recall"] == pytest.approx(1.0)
    assert saved[sonnet]["precision"] == pytest.approx(0.5)
    assert saved[sonnet]["cost_per_offer_usd"] == pytest.approx(0.015)
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", saved[sonnet]["date"])


def test_public_run_replaces_only_its_model_and_keeps_others(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    results_file: Path,
):  # fmt: skip
    _public_cases(tmp_path, monkeypatch, "accept", "accept")
    results_file.parent.mkdir(parents=True)
    haiku = _entry()
    results_file.write_text(json.dumps({TRIAGE_MODEL: haiku, "claude-sonnet-5-5": _entry(0.5)}))
    backend = FakeBackend([_result(80, 0.01)] * 3 + [_result(10, 0.01)] * 3)

    code, _ = _bench(capsys, backend, "--model", "claude-sonnet-5-5")

    assert code == 1  # 50 % recall < 90 % threshold, still measured and recorded
    saved = json.loads(results_file.read_text(encoding="utf-8"))
    assert saved[TRIAGE_MODEL] == haiku
    assert (saved["claude-sonnet-5-5"]["cases"], saved["claude-sonnet-5-5"]["recall"]) == (2, 0.5)


def test_failing_run_writes_nothing_and_exits_nonzero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    results_file: Path,
):  # fmt: skip
    results_file.parent.mkdir(parents=True)
    initial = json.dumps({TRIAGE_MODEL: _entry()})
    results_file.write_text(initial, encoding="utf-8")

    _public_cases(tmp_path, monkeypatch, "accept")
    all_errors = FakeBackend([AgentError("triage", FailureKind.UNKNOWN)] * 3)
    assert _bench(capsys, all_errors, "--min-score", "0")[0] != 0
    assert results_file.read_text(encoding="utf-8") == initial

    _public_cases(tmp_path, monkeypatch, "decline")
    assert _bench(capsys, FakeBackend([_result(10)] * 3))[0] != 0
    assert results_file.read_text(encoding="utf-8") == initial

    assert _bench(capsys, FakeBackend([]), "--model", "bad model")[0] != 0
    assert results_file.read_text(encoding="utf-8") == initial


def test_private_bench_never_writes_results(
    data_dir: Path, capsys: pytest.CaptureFixture[str], results_file: Path
):
    _case(data_dir, "a", "accept")
    code, _ = _bench(capsys, FakeBackend([_result(80)] * 3), "--private")

    assert code == 0 and not results_file.exists()


def test_api_bench_reads_results_handles_empty_and_reports_corrupt_file(
    tmp_path: Path, results_file: Path
):
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.get("/api/bench").json() == {"recall_threshold": 0.9, "triage": []}

        results_file.parent.mkdir(parents=True)
        results_file.write_text(json.dumps({"claude-sonnet-5-5": _entry(0.94, 0.88, 0.012),
                                            TRIAGE_MODEL: _entry()}))  # fmt: skip
        loaded = client.get("/api/bench")
        assert loaded.status_code == 200
        data = loaded.json()
        assert data["recall_threshold"] == 0.9
        assert [row["model"] for row in data["triage"]] == [TRIAGE_MODEL, "claude-sonnet-5-5"]
        assert data["triage"][0]["cost_per_offer_usd"] == 0.002

        results_file.write_text("{not valid json", encoding="utf-8")
        assert client.get("/api/bench").status_code == 500
