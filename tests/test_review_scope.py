import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml
from review_scope import main, scope

REVIEWER = Path(__file__).parents[1] / ".github/workflows/agent-reviewer.yml"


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
    """main with one commit, and a PR branch `work` with one reviewed commit, checked out."""
    _git(tmp_path, "init", "-q", "-b", "main")
    _git(tmp_path, "config", "user.email", "ada@example.org")
    _git(tmp_path, "config", "user.name", "Ada Martin")
    _commit(tmp_path, "README.md", "start")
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


VERDICT_AT, LATER = "2026-12-16T17:09:16Z", "2026-12-16T17:12:00Z"
CHANGES, READY = "Verdict: changes needed\n- `watch.py` drops offers.", "Verdict: ready to merge"


def _reviewer_runs(runs: list[dict[str, Any]], verdicts: tuple[str, ...] = (), fail: str = ""):
    """GitHub (the network): the reviewer's runs on `work`, newest first, and PR 7's verdicts."""

    def run(args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if fail and fail in " ".join(args):
            return subprocess.CompletedProcess(args, 1, "", "HTTP 502")
        if args[:2] == ["gh", "api"]:
            assert "/issues/7/comments" in args[-1]
            thread = [
                {"user": {"login": "claude[bot]"}, "body": body, "created_at": VERDICT_AT}
                for body in verdicts
            ]
            return subprocess.CompletedProcess(
                args, 0, "".join(f"{json.dumps(c)}\n" for c in thread), ""
            )
        assert args[:6] == ["gh", "run", "list", "--workflow", "agent-reviewer.yml", "--branch"]
        assert args[6] == "work"
        return subprocess.CompletedProcess(args, 0, json.dumps(runs), "")

    return run


def _review(run_id: int, sha: str, conclusion: str, at: str = "2026-12-16T17:02:00Z") -> Any:
    return {"databaseId": run_id, "headSha": sha, "conclusion": conclusion, "createdAt": at}


def test_a_failed_review_on_the_head_is_no_review_so_the_next_run_reviews_it(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """#829: a run that ended without a verdict, then a description edit on the same head."""
    reviewed = _head(repo)
    head = _commit(repo, "watch.py", "Watch: go on")
    runs = [_review(3, head, ""), _review(2, head, "failure"), _review(1, reviewed, "success")]
    assert main(["work", "3", head, "7"], run=_reviewer_runs(runs)) == 0
    assert capsys.readouterr().out.splitlines() == [f"previous={reviewed}", "mode=delta"]

    assert main(["work", "3", head, "7"], run=_reviewer_runs(runs[:2])) == 0
    assert capsys.readouterr().out.splitlines() == ["previous=", "mode=full"]


def test_a_review_that_succeeded_on_the_head_skips_the_next_run_on_it(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    head = _head(repo)
    assert main(["work", "3", head, "7"], run=_reviewer_runs([_review(2, head, "success")])) == 0
    assert capsys.readouterr().out.splitlines() == [f"previous={head}", "mode=skip"]


def _mode(repo: Path, reviewed: str, verdicts: tuple[str, ...], capsys: Any) -> str:
    """What the reviewer's run on the head reads, once `main` is fetched as in its checkout."""
    _git(repo, "update-ref", "refs/remotes/origin/main", "main")
    runs = [_review(1, reviewed, "success")]
    assert main(["work", "3", _head(repo), "7"], run=_reviewer_runs(runs, verdicts)) == 0
    return capsys.readouterr().out.splitlines()[1]


def _merge_main(repo: Path) -> None:
    _git(repo, "checkout", "-q", "main")
    _commit(repo, "other.py", "Offers: another PR merged meanwhile")
    _git(repo, "checkout", "-q", "work")
    _git(repo, "merge", "-q", "--no-ff", "-m", "Merge main", "main")


def test_ci_repairs_pushed_while_a_failed_review_waits_for_its_fix_are_not_reviewed(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """#934: the CI fixer pushed before the review fixer, and the same findings failed twice."""
    reviewed = _head(repo)
    _commit(repo, "watch.py", "Fix CI: sort the imports")
    _commit(repo, "test_watch.py", "Fix CI: format the test")
    assert _mode(repo, reviewed, (READY, CHANGES), capsys) == "mode=skip"


def test_a_merge_of_main_while_a_failed_review_waits_for_its_fix_is_not_reviewed(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    reviewed = _head(repo)
    _merge_main(repo)
    assert _mode(repo, reviewed, (CHANGES,), capsys) == "mode=skip"


@pytest.mark.parametrize("fix_first", [True, False])
def test_a_review_fix_merged_with_ci_repairs_is_reviewed_whichever_parent_it_is(
    repo: Path, capsys: pytest.CaptureFixture[str], fix_first: bool
):
    """The two fixers pushed at once: the second one merges the first one's commits."""
    reviewed = _head(repo)
    _git(repo, "checkout", "-q", "-b", "other")
    _commit(repo, "ci.py", "Fix CI: sort the imports")
    _git(repo, "checkout", "-q", "work")
    _commit(repo, "watch.py", "Fix review: keep the offer's state")
    if fix_first:
        _git(repo, "merge", "-q", "--no-ff", "-m", "Merge the other fixer's push", "other")
    else:
        _git(repo, "checkout", "-q", "other")
        _git(repo, "merge", "-q", "--no-ff", "-m", "Merge the other fixer's push", "work")
        _git(repo, "branch", "-f", "work", "other")
        _git(repo, "checkout", "-q", "work")
    _merge_main(repo)
    assert _mode(repo, reviewed, (CHANGES,), capsys) == "mode=delta"


def test_a_skipped_repair_is_read_with_the_review_fix_that_follows_it(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """The run that skipped the repair is green, yet it reviewed nothing."""
    reviewed = _head(repo)
    repair = _commit(repo, "watch.py", "Fix CI: sort the imports")
    head = _commit(repo, "watch.py", "Fix review: keep the offer's state")
    runs = [_review(2, repair, "success", LATER), _review(1, reviewed, "success")]
    assert main(["work", "3", head, "7"], run=_reviewer_runs(runs, (CHANGES,))) == 0
    assert capsys.readouterr().out.splitlines() == [f"previous={reviewed}", "mode=delta"]


def test_a_ci_repair_after_a_ready_verdict_still_gets_a_verdict(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    """ADR 0015: the new head needs its own verdict to merge itself."""
    reviewed = _head(repo)
    _commit(repo, "watch.py", "Fix CI: sort the imports")
    assert _mode(repo, reviewed, (CHANGES, READY), capsys) == "mode=delta"


def test_verdicts_that_cannot_be_read_fail_the_run_instead_of_skipping_the_review(
    repo: Path, capsys: pytest.CaptureFixture[str]
):
    reviewed = _head(repo)
    head = _commit(repo, "watch.py", "Fix CI: sort the imports")
    run = _reviewer_runs([_review(1, reviewed, "success")], (CHANGES,), fail="/comments")
    with pytest.raises(subprocess.CalledProcessError):
        main(["work", "3", head, "7"], run=run)
    assert "mode=" not in capsys.readouterr().out


def test_the_workflow_runs_on_every_push_and_skips_the_review_on_skip():
    workflow = yaml.safe_load(REVIEWER.read_text())
    job = workflow["jobs"]["review"]
    assert "claude[bot]" not in job["if"]  # every push, whoever pushed it
    steps = job["steps"]
    run = "\n".join(step.get("run", "") for step in steps)
    assert 'tools/review_scope.py "$BRANCH" "$RUN_ID" "$HEAD_SHA" "$PR"' in run
    assert "--status success" not in run  # the tool reads each run's conclusion itself
    review = next(step for step in steps if "prompt" in step.get("with", {}))
    assert review["if"] == "steps.scope.outputs.mode != 'skip'"
    assert "steps.scope.outputs.previous" in review["with"]["prompt"]
