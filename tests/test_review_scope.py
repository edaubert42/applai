import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from review_scope import main, scope

REVIEWER = Path(__file__).parents[1] / ".github/workflows/agent-reviewer.yml"
Out = pytest.CaptureFixture[str]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)
    return done.stdout.decode().strip()


def _commit(repo: Path, name: str, subject: str) -> str:
    (repo / name).write_text(subject + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", subject)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """main with one commit, fetched as origin/main (the reviewer's checkout), and a PR branch
    `work` with one reviewed commit, checked out."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "ada@example.org")
    _git(tmp_path, "config", "user.name", "Ada Martin")
    _commit(tmp_path, "README.md", "start")
    _git(tmp_path, "update-ref", "refs/remotes/origin/main", "main")
    _git(tmp_path, "checkout", "-q", "-b", "work")
    _commit(tmp_path, "watch.py", "Watch: read every offer")
    monkeypatch.chdir(tmp_path)
    return tmp_path


def _head(repo: Path) -> str:
    return _git(repo, "rev-parse", "HEAD")


def test_no_earlier_review_reads_the_whole_pr(repo: Path):
    assert scope("", _head(repo)) == "full"


def test_an_unknown_earlier_commit_reads_the_whole_pr(repo: Path):
    assert scope("0" * 40, _head(repo)) == "full"


def test_no_new_commit_since_the_review_skips_it(repo: Path):
    assert scope(_head(repo), _head(repo)) == "skip"


def test_only_ci_repairs_since_the_review_get_a_new_verdict(repo: Path):
    reviewed = _head(repo)
    _commit(repo, "watch.py", "Fix CI: sort the imports")
    _commit(repo, "test_watch.py", "Fix CI: format the test")
    assert scope(reviewed, _head(repo)) == "delta"


def test_merging_main_gets_a_new_verdict(repo: Path):
    reviewed = _head(repo)
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "other.py", "Offers: another PR merged meanwhile")
    _git(repo, "checkout", "-q", "work")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge main", "main")
    assert scope(reviewed, _head(repo)) == "delta"


@pytest.mark.parametrize("subject", ["Fix review: keep the offer's state", "Watch: go on"])
def test_a_review_fix_or_an_owner_commit_reads_only_what_changed(repo: Path, subject: str):
    reviewed = _head(repo)
    _commit(repo, "watch.py", "Fix CI: sort the imports")
    _commit(repo, "watch.py", subject)
    assert scope(reviewed, _head(repo)) == "delta"


CHANGES = "Verdict: changes needed\n- `watch.py` drops offers without a title."
READY = "Verdict: ready to merge"


def _github(runs: list[dict[str, Any]], verdicts: list[tuple[str, str]], fail: str = ""):
    """gh on PR #7 of the branch `work` (the network): the PR's number, its comments and the
    reviewer's runs, newest first. The call naming `fail` fails, as during an API outage."""
    thread = [{"user": {"login": "claude[bot]"}, "body": b, "created_at": t} for t, b in verdicts]

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if fail and fail in " ".join(args):
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
        if args[:3] == ["gh", "run", "list"]:
            assert args[3:7] == ["--workflow", "agent-reviewer.yml", "--branch", "work"]
            return subprocess.CompletedProcess(args, 0, json.dumps(runs), "")
        if args[:3] == ["gh", "pr", "view"]:
            assert args[3:] == ["work", "--json", "number", "--jq", ".number"]
            return subprocess.CompletedProcess(args, 0, "7\n", "")
        assert args[:5] == ["gh", "api", "--paginate", "--jq", ".[]"], args
        assert args[5].startswith("repos/{owner}/{repo}/issues/7/comments?")
        return subprocess.CompletedProcess(args, 0, "".join(json.dumps(c) + "\n" for c in thread))

    return run


def _review(run_id: int, sha: str, conclusion: str, at: str = "17:05") -> dict[str, Any]:
    created = f"2026-12-16T{at}:00Z"
    return {"databaseId": run_id, "headSha": sha, "conclusion": conclusion, "createdAt": created}


def _verdict(body: str, at: str = "17:09") -> tuple[str, str]:
    return f"2026-12-16T{at}:16Z", body


def _scope(out: Out, head: str, runs: list[dict[str, Any]], verdicts: list[Any]) -> list[str]:
    """What review_scope.py prints for this run (id 9) on `head` of the branch `work`."""
    assert main(["work", "9", head], run=_github(runs, verdicts)) == 0
    return out.readouterr().out.splitlines()


def _merge_main(repo: Path) -> str:
    """Another PR merged on main meanwhile, fetched, then merged into `work`."""
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "other.py", "Offers: another PR merged meanwhile")
    _git(repo, "update-ref", "refs/remotes/origin/main", "main")
    _git(repo, "checkout", "-q", "work")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge main", "main")
    return _head(repo)


def test_a_failed_review_on_the_head_is_no_review_so_the_next_run_reviews_it(
    repo: Path, capsys: Out
):
    """#829: a run that ended without a verdict, then a description edit on the same head."""
    reviewed = _head(repo)
    head = _commit(repo, "watch.py", "Watch: go on")
    runs = [_review(9, head, "", "17:30"), _review(2, head, "failure", "17:20"),
            _review(1, reviewed, "success")]  # fmt: skip
    assert _scope(capsys, head, runs, [_verdict(READY)]) == [f"previous={reviewed}", "mode=delta"]
    assert _scope(capsys, head, runs[:2], []) == ["previous=", "mode=full"]


def test_a_review_that_succeeded_on_the_head_skips_the_next_run_on_it(repo: Path, capsys: Out):
    head = _head(repo)
    runs = [_review(2, head, "success")]
    assert _scope(capsys, head, runs, [_verdict(READY)]) == [f"previous={head}", "mode=skip"]


def test_ci_repairs_while_a_failed_review_waits_for_its_fix_get_no_verdict(repo: Path, capsys: Out):
    """#934: verdict 1 `changes needed`, then the CI fixer pushed `Fix CI:` commits."""
    reviewed = _head(repo)
    _commit(repo, "watch.py", "Fix CI: sort the imports")
    head = _commit(repo, "test_watch.py", "Fix CI: format the test")
    runs = [_review(9, head, "", "17:11"), _review(1, reviewed, "success")]
    assert _scope(capsys, head, runs, [_verdict(CHANGES)])[1] == "mode=skip"


def test_a_merge_of_main_while_a_failed_review_waits_for_its_fix_gets_no_verdict(
    repo: Path, capsys: Out
):
    reviewed = _head(repo)
    head = _merge_main(repo)
    runs = [_review(9, head, "", "17:11"), _review(1, reviewed, "success")]
    assert _scope(capsys, head, runs, [_verdict(CHANGES)])[1] == "mode=skip"


@pytest.mark.parametrize("first", ["ci", "review"])
def test_a_review_fix_merged_with_ci_repairs_is_read_with_them(repo: Path, first: str, capsys: Out):
    """The CI fixer and the review fixer pushed from the same reviewed head; either merged."""
    reviewed = _head(repo)
    _git(repo, "checkout", "-q", "-b", "ci")
    _commit(repo, "test_watch.py", "Fix CI: format the test")
    _git(repo, "checkout", "-q", "-b", "review", reviewed)
    _commit(repo, "watch.py", "Fix review: keep offers without a title")
    _git(repo, "checkout", "-q", "-B", "work", first)
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge", "review" if first == "ci" else "ci")
    head = _head(repo)
    runs = [_review(9, head, "", "17:18"), _review(1, reviewed, "success")]
    assert _scope(capsys, head, runs, [_verdict(CHANGES)]) == [f"previous={reviewed}", "mode=delta"]


def test_a_ci_repair_after_ready_to_merge_gets_a_new_verdict(repo: Path, capsys: Out):
    """ADR 0015: the new head needs a verdict of its own to merge itself."""
    reviewed = _head(repo)
    head = _commit(repo, "watch.py", "Fix CI: sort the imports")
    runs = [_review(9, head, "", "17:11"), _review(1, reviewed, "success")]
    assert _scope(capsys, head, runs, [_verdict(READY)]) == [f"previous={reviewed}", "mode=delta"]


def test_the_review_fix_after_skipped_ci_repairs_is_read_from_the_reviewed_head(
    repo: Path, capsys: Out
):
    """The run that skipped the `Fix CI:` head succeeded, but it reviewed nothing."""
    reviewed = _head(repo)
    repaired = _commit(repo, "test_watch.py", "Fix CI: format the test")
    head = _commit(repo, "watch.py", "Fix review: keep offers without a title")
    runs = [_review(9, head, "", "17:18"), _review(2, repaired, "success", "17:11"),
            _review(1, reviewed, "success")]  # fmt: skip
    assert _scope(capsys, head, runs, [_verdict(CHANGES)]) == [f"previous={reviewed}", "mode=delta"]


@pytest.mark.parametrize("fail", ["pr view", "/comments?"])
def test_verdicts_that_cannot_be_read_fail_the_run_instead_of_skipping_the_review(
    repo: Path, fail: str, capsys: Out
):
    reviewed = _head(repo)
    head = _commit(repo, "watch.py", "Fix CI: sort the imports")
    runs = [_review(9, head, "", "17:11"), _review(1, reviewed, "success")]
    github = _github(runs, [_verdict(CHANGES)], fail)
    assert main(["work", "9", head], run=github) == 1
    out, err = capsys.readouterr()
    assert "mode=" not in out
    assert "the reviewer's verdicts: gh failed (1)" in err


def test_the_workflow_runs_on_every_push_and_skips_the_review_on_skip():
    workflow = yaml.safe_load(REVIEWER.read_text())
    job = workflow["jobs"]["review"]
    assert "claude[bot]" not in job["if"]  # every push, whoever pushed it
    steps = job["steps"]
    run = "\n".join(step.get("run", "") for step in steps)
    assert 'tools/review_scope.py "$BRANCH" "$RUN_ID" "$HEAD_SHA"' in run
    assert "--status success" not in run  # the tool reads each run's conclusion itself
    review = next(step for step in steps if "prompt" in step.get("with", {}))
    assert review["if"] == "steps.scope.outputs.mode != 'skip'"
    assert "steps.scope.outputs.previous" in review["with"]["prompt"]
