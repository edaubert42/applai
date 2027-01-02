"""When the coder stops with questions, the answerer answers them and the coder starts again.

An owner question left unanswered for 2 hours takes the coder's recommended answer (the sweep).
GitHub is faked through `gh` (the network); the workflows are read at the paths GitHub runs.
"""

import json
import os
import re
import shlex
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from questions import (
    ANSWERER_REFUSED,
    ANSWERER_STARTED,
    CUT_AGAIN,
    CUT_RESTART,
    NOT_STARTED,
    RETRIED,
    default_answers,
    main,
    pending,
    sweep,
)

WORKFLOW = Path(__file__).parents[1] / ".github/workflows/agent-coder.yml"
SWEEP = Path(__file__).parents[1] / ".github/workflows/agent-sweep.yml"
OWNER = "owner-example"
AGENT = "claude[bot]"
BOT = "github-actions[bot]"

QUESTIONS = "Questions:\n\n1. Is the font self-hosted? Recommended: yes."
ANSWERED = "Answers:\n\n1. Yes (recommended, no source against it)."
FOR_OWNER = "Answers:\n\n1. Yes (docs/design.md:4).\n\nOwner:\n\n2. The issue's colour is invalid."

# A round where the answerer leaves questions 2, 3 and 4, or only 2, to the owner.
ROUND = (
    "Questions:\n\n"
    "1. Is the font self-hosted? **Recommended:** yes.\n"
    "2. Which shade for the banner?\n   *Recommended:* #FF9A92, the design's coral.\n"
    "3. [sending] May the filler click the form's last button? Recommended: no.\n"
    "4. Which city does Camille Martin live in?\n"
)
LEFT_234 = (
    "Answers:\n\n1. Yes (docs/design.md:4).\n\nOwner:\n\n"
    "2. The issue's colour is invalid.\n3. It touches sending (ADR 0003).\n4. No source.\n"
)
LEFT_2 = "Answers:\n\n1. Yes (docs/design.md:4).\n\nOwner:\n\n2. The issue's colour is invalid.\n"
DEFAULT_1 = "Default answers:\n\n1. the coder's recommended answer applies\n"
DEFAULT_2 = "Default answers:\n\n2. the coder's recommended answer applies\n"


def _comment(login: str, body: str, ago: timedelta = timedelta(0)) -> dict[str, Any]:
    created = (datetime.now(UTC) - ago).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"user": {"login": login}, "body": body, "created_at": created}


class FakeGh:
    """Stands in for GitHub: serves one issue's comments, one per line as `--jq .[]` prints them."""

    def __init__(self, comments: list[dict[str, Any]]) -> None:
        self.comments = comments

    def __call__(self, args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        assert args == [
            "gh",
            "api",
            "--paginate",
            "--jq",
            ".[]",
            "repos/{owner}/{repo}/issues/40/comments?per_page=100",
        ], args
        out = "".join(f"{json.dumps(c)}\n" for c in self.comments)
        return subprocess.CompletedProcess(args, 0, stdout=out, stderr="")


@pytest.fixture(autouse=True)
def owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", OWNER)


def _next(capsys: pytest.CaptureFixture[str], *comments: dict[str, Any]) -> str:
    assert main(["next", "40"], run=FakeGh(list(comments))) == 0
    return capsys.readouterr().out.strip()


def test_first_questions_go_to_the_answerer(capsys: pytest.CaptureFixture[str]):
    assert _next(capsys, _comment(AGENT, QUESTIONS)) == "answer"


def test_all_questions_answered_restarts_the_coder(capsys: pytest.CaptureFixture[str]):
    assert _next(capsys, _comment(AGENT, QUESTIONS), _comment(AGENT, ANSWERED)) == "restart"


def test_a_question_left_for_the_owner_keeps_the_coder_waiting(
    capsys: pytest.CaptureFixture[str],
):
    assert _next(capsys, _comment(AGENT, QUESTIONS), _comment(AGENT, FOR_OWNER)) == "owner"


def test_a_second_round_of_questions_goes_to_the_owner(capsys: pytest.CaptureFixture[str]):
    thread = [_comment(AGENT, QUESTIONS), _comment(AGENT, ANSWERED), _comment(AGENT, QUESTIONS)]
    assert _next(capsys, *thread) == "owner"


def test_the_owner_replying_to_waiting_questions_restarts_the_coder(
    capsys: pytest.CaptureFixture[str],
):
    reply = _comment(OWNER, "2. Use #FF9A92.")
    assert _next(capsys, _comment(AGENT, QUESTIONS), _comment(AGENT, FOR_OWNER), reply) == "restart"
    assert _next(capsys, _comment(AGENT, QUESTIONS), reply) == "restart"


def test_a_comment_by_anyone_else_restarts_nothing(capsys: pytest.CaptureFixture[str]):
    stranger = _comment("passer-by", "Answers:\n\n1. No.")
    assert (
        _next(capsys, _comment(AGENT, QUESTIONS), _comment(AGENT, FOR_OWNER), stranger) == "owner"
    )
    assert _next(capsys, _comment(AGENT, QUESTIONS), _comment("passer-by", "Go on.")) == "answer"


def test_an_owner_comment_with_no_question_asked_restarts_nothing(
    capsys: pytest.CaptureFixture[str],
):
    assert _next(capsys, _comment(OWNER, "Context for the coder.")) == "none"


# The answerer answered everything, yet left a step to the owner (#283); the owner replies.
REPLIED = [_comment(AGENT, QUESTIONS), _comment(AGENT, ANSWERED), _comment(OWNER, "Done. Go on.")]


def test_the_owners_reply_after_a_fully_answered_round_restarts_the_coder_on_its_branch(
    capsys: pytest.CaptureFixture[str], ready_step: "ReadyStep"
):
    assert _next(capsys, *REPLIED) == "restart"
    assert ready_step("issue_comment", REPLIED) == (0, True, [])


def test_the_owners_reply_with_a_pr_open_starts_nothing_and_opens_nothing_twice(
    ready_step: "ReadyStep",
):
    assert ready_step("issue_comment", REPLIED, pr=True) == (0, False, [])
    assert not [c for c in ready_step.calls() if c[:2] in (["pr", "create"], ["workflow", "run"])]


def test_new_questions_after_the_owners_reply_go_to_the_owner(capsys: pytest.CaptureFixture[str]):
    assert _next(capsys, *REPLIED, _comment(AGENT, QUESTIONS)) == "owner"


def test_default_answers_for_every_open_question_restart_the_coder(
    capsys: pytest.CaptureFixture[str],
):
    waiting = [_comment(AGENT, ROUND), _comment(AGENT, LEFT_2)]
    assert _next(capsys, *waiting, _comment(BOT, DEFAULT_2)) == "restart"
    assert _next(capsys, *waiting, _comment("passer-by", DEFAULT_2)) == "owner"
    assert _next(capsys, *waiting, _comment(AGENT, DEFAULT_2)) == "owner"
    # Questions 3 and 4 still wait for the owner.
    partly = [_comment(AGENT, ROUND), _comment(AGENT, LEFT_234), _comment(BOT, DEFAULT_2)]
    assert _next(capsys, *partly) == "owner"
    again = [_comment(AGENT, QUESTIONS), _comment(AGENT, ANSWERED), _comment(AGENT, QUESTIONS)]
    assert _next(capsys, *again, _comment(BOT, DEFAULT_1)) == "restart"


HOURS_2_01 = timedelta(hours=2, minutes=1)
HOURS_1_59 = timedelta(hours=1, minutes=59)


def _left(*bodies: str, ago: timedelta = HOURS_2_01) -> list[dict[str, Any]]:
    return [_comment(AGENT, body, ago) for body in bodies]


def _select(comments: list[dict[str, Any]]) -> str | None:
    return default_answers(comments, OWNER, datetime.now(UTC))


def test_an_owner_question_left_2_hours_takes_the_recommended_answer():
    assert _select(_left(ROUND, LEFT_2)) == DEFAULT_2
    second_round = [*_left(QUESTIONS, ANSWERED, ago=timedelta(hours=9)), *_left(QUESTIONS)]
    assert _select(second_round) == DEFAULT_1


def test_an_owner_question_younger_than_2_hours_or_answered_by_the_owner_waits():
    assert _select(_left(ROUND, LEFT_2, ago=HOURS_1_59)) is None
    replied = _comment(OWNER, "2. Keep the coral.", timedelta(hours=1))
    assert _select([*_left(ROUND, LEFT_2), replied]) is None
    assert _select(_left(ROUND, ago=timedelta(hours=5))) is None  # the answerer's turn


class FakeGitHub:
    """Stands in for GitHub for the sweep: open `ready-for-agent` issues and their comments.

    Records the comments posted and the coders started. Every `gh` call whose arguments
    contain `fail` fails, as during an API outage.
    """

    def __init__(
        self,
        issues: dict[int, list[dict[str, Any]]],
        fail: str = "",
        branches: tuple[int, ...] = (),
        prs: tuple[int, ...] = (),
    ) -> None:
        self.issues = issues
        self.fail = fail
        self.branches = branches  # issues the coder pushed a branch for
        self.prs = prs  # issues whose branch has an open PR
        self.posted: list[tuple[int, str]] = []
        self.started: list[int] = []
        self.answerer_started: list[int] = []

    def __call__(self, args: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        if self.fail and self.fail in " ".join(args):
            return subprocess.CompletedProcess(args, 1, stdout="", stderr="HTTP 502")
        return subprocess.CompletedProcess(args, 0, stdout=self._serve(args), stderr="")

    def _serve(self, args: list[str]) -> str:
        comments = re.compile(r"repos/\{owner\}/\{repo\}/issues/(\d+)/comments\?per_page=100")
        match args:
            case ["gh", "issue", "list", "--label", "ready-for-agent", "--state", "open", *_]:
                return json.dumps([{"number": n} for n in self.issues])
            case ["gh", "api", "--paginate", "--jq", ".[]", path] if comments.fullmatch(path):
                number = int(path.split("/")[4])
                return "".join(f"{json.dumps(c)}\n" for c in self.issues[number])
            case ["gh", "api", "--paginate", "--jq", ".[]", path] if path.endswith(
                "/events?per_page=100"
            ):
                label = {"name": "ready-for-agent"}
                return json.dumps({"event": "labeled", "actor": {"login": OWNER}, "label": label})
            case ["gh", "api", path] if "/git/matching-refs/heads/agent/issue-" in path:
                number = int(path.rsplit("-", 2)[-2])
                pushed = number in self.branches
                return json.dumps([{"ref": f"refs/heads/agent/issue-{number}-x"}] if pushed else [])
            case ["gh", "pr", "list", "--head", branch, "--state", "open", "--json", "number"]:
                number = int(branch.split("-")[1])
                return json.dumps([{"number": 7}] if number in self.prs else [])
            case ["gh", "api", path] if re.fullmatch(r"repos/\{owner\}/\{repo\}/issues/\d+", path):
                return json.dumps({"state": "open", "body": "## Blocked by\n\nNone.\n"})
            case ["gh", "issue", "comment", number, "--body", body]:
                self.issues[int(number)].append(_comment(BOT, body))
                self.posted.append((int(number), body))
                return ""
            case ["gh", "workflow", "run", "agent-coder.yml", "-f", issue]:
                self.started.append(int(issue.removeprefix("issue=")))
                return ""
            case ["gh", "workflow", "run", "agent-coder.yml", "-f", issue, "-f", "answer=true"]:
                self.answerer_started.append(int(issue.removeprefix("issue=")))
                return ""
            case _:
                raise AssertionError(args)


def test_the_sweep_answers_by_default_and_starts_the_coder_when_nothing_is_left():
    github = FakeGitHub({40: _left(ROUND, LEFT_2), 41: [_comment(AGENT, QUESTIONS, MINUTES_59)]})
    assert main(["sweep"], run=github) == 0
    assert github.posted == [(40, DEFAULT_2)]
    assert github.started == [40]
    assert github.answerer_started == []


def test_a_sending_question_or_one_without_recommendation_waits_for_the_owner(
    capsys: pytest.CaptureFixture[str],
):
    github = FakeGitHub({40: _left(ROUND, LEFT_234)})
    assert main(["sweep"], run=github) == 0
    owner_part = "\nOwner:\n\n3. tagged [sending]\n4. no recommended answer\n"
    assert github.posted == [(40, DEFAULT_2 + owner_part)]
    assert github.started == []
    assert "#40: questions 3, 4 wait for the owner" in capsys.readouterr().out
    # The answerer can tag a question too.
    tagged = "Answers:\n\n1. Yes (docs/design.md:4).\n\nOwner:\n\n2. [sending] Who clicks it.\n"
    unrecommended = "Answers:\n\nOwner:\n\n4. No source.\n"
    nothing = FakeGitHub({40: _left(ROUND, tagged), 41: _left(ROUND, unrecommended)})
    assert main(["sweep"], run=nothing) == 0
    assert (nothing.posted, nothing.started) == ([], [])


def test_a_second_sweep_on_the_same_round_posts_nothing():
    github = FakeGitHub({40: _left(ROUND, LEFT_234), 41: _left(ROUND, LEFT_2)})
    assert main(["sweep"], run=github) == 0
    assert main(["sweep"], run=github) == 0
    assert [number for number, _ in github.posted] == [40, 41]
    assert github.started == [41]


@pytest.mark.parametrize("fail", ["issue list", "comments?per_page", "issue comment"])
def test_gh_failing_posts_nothing_starts_nothing_and_the_next_run_tries_again(
    capsys: pytest.CaptureFixture[str], fail: str
):
    github = FakeGitHub({40: _left(ROUND, LEFT_2)}, fail=fail)
    assert main(["sweep"], run=github) == 1
    assert (github.posted, github.started) == ([], [])
    assert "gh failed" in capsys.readouterr().out
    github.fail = ""
    assert main(["sweep"], run=github) == 0
    assert (github.posted, github.started) == ([(40, DEFAULT_2)], [40])


def test_a_coder_that_failed_to_start_is_started_by_a_later_sweep(
    capsys: pytest.CaptureFixture[str],
):
    github = FakeGitHub({40: _left(ROUND, LEFT_2)}, fail="workflow run")
    assert main(["sweep"], run=github) == 1
    assert "#40: gh failed" in capsys.readouterr().out
    github.fail = ""
    assert main(["sweep"], run=github) == 0
    assert github.started == []  # the coder may still be running: wait as long again
    github.issues[40][-1] = _comment(BOT, DEFAULT_2, HOURS_2_01)
    assert main(["sweep"], run=github) == 0
    assert (len(github.posted), github.started) == (2, [40])
    assert github.posted[-1][1] == RETRIED
    # The run was cancelled or timed out: no second retry, however old the comments are.
    for comment in github.issues[40]:
        comment["created_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert main(["sweep"], run=github) == 0
    assert (len(github.posted), github.started) == (2, [40])


def _failed_start() -> FakeGitHub:
    """An issue whose default answers, 2 hours old, did not start the coder."""
    return FakeGitHub({40: [*_left(ROUND, LEFT_2), _comment(BOT, DEFAULT_2, HOURS_2_01)]})


def test_a_retry_whose_mark_fails_starts_nothing_and_the_next_run_tries_again(
    capsys: pytest.CaptureFixture[str],
):
    github = _failed_start()
    github.fail = "issue comment"
    assert main(["sweep"], run=github) == 1
    assert (github.posted, github.started) == ([], [])
    assert "#40: gh failed" in capsys.readouterr().out
    github.fail = ""
    assert main(["sweep"], run=github) == 0
    assert (github.posted, github.started) == ([(40, RETRIED)], [40])


def test_a_retry_that_fails_to_start_is_not_retried_again(capsys: pytest.CaptureFixture[str]):
    github = _failed_start()
    github.fail = "workflow run"
    assert main(["sweep"], run=github) == 1
    out = capsys.readouterr().out
    assert "the owner starts it" in out and "tries again" not in out
    assert (github.posted, github.started) == ([(40, RETRIED), (40, NOT_STARTED)], [])
    github.fail = ""
    for comment in github.issues[40]:
        comment["created_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert main(["sweep"], run=github) == 0
    assert github.started == []  # the owner starts it


# The coder's stop comments, as agent-coder.yml posts them with tools/run_report.py.
STOP = "Coder: stopped without a PR or questions (https://github.com/example/runs/1).\n\n"
ERROR_STOP = STOP + (
    "Ended: on an error.\n\nDenied: none.\n\n"
    "Last message:\n~~~\nYou've hit your 5-hour limit · resets 11:20pm (UTC)\n~~~"
)
# What the agent wrote sits in a code block: it counts for nothing.
NORMAL_STOP = (
    STOP + "Ended: normally.\n\nDenied: none.\n\nLast message:\n~~~\nEnded: on an error.\n~~~"
)
CUT_STOP = STOP + "Ended: at the time limit.\n\nNo execution file: nothing to say.\n"
HOUR_1_01 = timedelta(hours=1, minutes=1)
MINUTES_59 = timedelta(minutes=59)


def _again(n: int) -> str:
    return f"Sweep: coder started again ({n}/3)."


def test_an_error_stop_an_hour_old_with_no_open_pr_starts_the_coder_again():
    github = FakeGitHub(
        {
            40: [_comment(BOT, ERROR_STOP, HOUR_1_01)],
            41: [_comment(BOT, ERROR_STOP, MINUTES_59)],
            42: [_comment(BOT, NORMAL_STOP, HOUR_1_01)],
            43: [_comment(BOT, ERROR_STOP, HOUR_1_01)],  # its PR is open
            44: [*_left(QUESTIONS, ANSWERED), _comment(BOT, ERROR_STOP, HOUR_1_01)],
            45: [_comment(BOT, ERROR_STOP, HOUR_1_01)],
        },
        branches=(43, 44, 45),
        prs=(43,),
    )
    assert main(["sweep"], run=github) == 0
    assert github.started == [40, 44, 45]  # 44 and 45 start again on their branch
    assert github.posted == [(40, _again(1)), (44, _again(1)), (45, _again(1))]
    # One restart per error stop: the next sweep waits for the coder's next stop.
    assert main(["sweep"], run=github) == 0
    assert github.started == [40, 44, 45]


NOW = datetime(2026, 11, 27, 18, 0, tzinfo=UTC)


def _at(body: str, hours_ago: int) -> dict[str, Any]:
    return {
        "user": {"login": BOT},
        "body": body,
        "created_at": (NOW - timedelta(hours=hours_ago)).isoformat(),
    }


def test_a_fourth_restart_the_same_utc_day_is_refused_and_left_to_the_owner(
    capsys: pytest.CaptureFixture[str],
):
    stops = [_at(ERROR_STOP, 9), _at(_again(1), 8), _at(ERROR_STOP, 7), _at(_again(2), 6)]
    stops += [_at(ERROR_STOP, 5), _at(_again(3), 4), _at(ERROR_STOP, 2)]
    github = FakeGitHub({40: list(stops)})
    assert sweep(github, OWNER, NOW) == 0
    assert github.started == []
    [(number, refused)] = github.posted
    assert number == 40 and refused.startswith("Sweep:") and "owner" in refused
    assert "#40" in capsys.readouterr().out
    assert sweep(github, OWNER, NOW + timedelta(days=1)) == 0  # refused once, and for good
    assert len(github.posted) == 1 and github.started == []
    # Yesterday's restarts do not count.
    tomorrow = FakeGitHub({40: stops})
    assert sweep(tomorrow, OWNER, NOW + timedelta(hours=7)) == 0
    assert (tomorrow.posted, tomorrow.started) == ([(40, _again(1))], [40])


def test_a_cut_coder_starts_again_once_an_hour_later(capsys: pytest.CaptureFixture[str]):
    github = FakeGitHub(
        {
            40: [_comment(BOT, CUT_STOP, HOUR_1_01)],
            41: [_comment(BOT, CUT_STOP, MINUTES_59)],
            42: [_comment(BOT, CUT_STOP, HOUR_1_01)],  # its branch is pushed, with no PR
            43: [_comment(BOT, CUT_STOP, HOUR_1_01)],  # its PR is open
        },
        branches=(42, 43),
        prs=(43,),
    )
    assert pending(github, OWNER, datetime.now(UTC)) == 0
    assert capsys.readouterr().out.strip() == "true"
    assert main(["sweep"], run=github) == 0
    assert (github.started, github.posted) == ([40, 42], [(40, CUT_RESTART), (42, CUT_RESTART)])
    assert main(["sweep"], run=github) == 0
    assert github.started == [40, 42]


def test_a_coder_cut_again_asks_once_for_a_split(capsys: pytest.CaptureFixture[str]):
    day, hours = timedelta(days=1), timedelta(hours=3)
    thread = [_comment(BOT, CUT_STOP, day), _comment(BOT, CUT_RESTART, day)]
    github = FakeGitHub({40: [*thread, _comment(BOT, CUT_STOP, HOUR_1_01)]})
    assert pending(github, OWNER, datetime.now(UTC)) == 0
    assert capsys.readouterr().out.strip() == "false"  # no probe of Claude for it
    assert main(["sweep"], run=github) == 0
    assert main(["sweep"], run=github) == 0
    assert (github.started, github.posted) == ([], [(40, CUT_AGAIN)])
    assert "split" in CUT_AGAIN and "#40" in capsys.readouterr().out
    # An API error keeps its own restarts, before a cut or after two.
    after = [*thread, _comment(BOT, CUT_STOP, hours), _comment(BOT, ERROR_STOP, HOUR_1_01)]
    before = [_comment(BOT, ERROR_STOP, day), _comment(BOT, CUT_STOP, HOUR_1_01)]
    errors = FakeGitHub({41: after, 42: before})
    assert main(["sweep"], run=errors) == 0
    assert errors.started == [41, 42]


def test_a_cut_and_an_api_error_each_keep_their_own_restarts():
    errors = [_at(ERROR_STOP, 9), _at(_again(1), 8), _at(ERROR_STOP, 7), _at(_again(2), 6)]
    github = FakeGitHub(
        {
            40: [*errors, _at(ERROR_STOP, 5), _at(_again(3), 4), _at(CUT_STOP, 2)],
            41: [_at(CUT_STOP, 11), _at(CUT_RESTART, 10), *errors, _at(ERROR_STOP, 2)],
        }
    )
    assert sweep(github, OWNER, NOW) == 0
    assert github.posted == [(40, CUT_RESTART), (41, _again(3))]
    assert github.started == [40, 41]


def test_a_failed_start_leaves_no_sweep_comment_and_the_next_run_tries_again(
    capsys: pytest.CaptureFixture[str],
):
    github = FakeGitHub({40: [_comment(BOT, ERROR_STOP, HOUR_1_01)]}, fail="workflow run")
    assert main(["sweep"], run=github) == 1
    assert (github.posted, github.started) == ([], [])
    assert "#40: gh failed" in capsys.readouterr().out
    github.fail = ""
    assert main(["sweep"], run=github) == 0
    assert (github.posted, github.started) == ([(40, _again(1))], [40])


def test_the_sweep_runs_every_hour_and_by_hand_on_main():
    workflow = yaml.safe_load(SWEEP.read_text())
    assert {"schedule", "workflow_dispatch"} <= set(workflow[True])  # `on:` is read as True
    assert workflow[True]["schedule"][0]["cron"].split()[1:] == ["*", "*", "*", "*"]
    assert workflow["jobs"]["due"]["if"] == "github.ref == 'refs/heads/main'"
    job = workflow["jobs"]["sweep"]
    assert set(job["permissions"]) == {"actions", "contents", "issues", "pull-requests"}
    steps = job["steps"]
    scripts = "\n".join(s.get("run", "") for s in steps)
    assert "python3 tools/questions.py pending" in scripts
    assert "python3 tools/pr_restart.py pending" in scripts
    assert "python3 tools/questions.py sweep" in scripts
    assert "python3 tools/pr_restart.py sweep" in scripts
    probe = next(s for s in steps if s.get("id") == "probe")
    assert "claude-code-action" in probe["uses"]
    assert probe["if"] == "steps.pending.outputs.any == 'true'"
    assert probe["continue-on-error"] is True
    sweep_step = next(s for s in steps if "tools/questions.py sweep" in s.get("run", ""))
    assert (
        sweep_step["if"]
        == "steps.pending.outputs.any != 'true' || steps.quota.outputs.ok == 'true'"
    )


def test_an_unanswered_questions_round_over_an_hour_old_restarts_the_answerer(
    capsys: pytest.CaptureFixture[str],
):
    github = FakeGitHub(
        {
            40: [_comment(AGENT, QUESTIONS, HOUR_1_01)],
            41: [_comment(AGENT, QUESTIONS, MINUTES_59)],
            42: [_comment(AGENT, QUESTIONS, HOUR_1_01)],  # branch exists, no PR
            43: [_comment(AGENT, QUESTIONS, HOUR_1_01)],  # open PR exists
        },
        branches=(42, 43),
        prs=(43,),
    )
    assert main(["sweep"], run=github) == 0
    assert github.answerer_started == [40, 42]
    assert github.started == []
    assert github.posted == [
        (40, f"{ANSWERER_STARTED} (1/3)."),
        (42, f"{ANSWERER_STARTED} (1/3)."),
    ]
    # Next sweep within 1h waits; past 3 restarts today, refuses and leaves to the owner.
    assert main(["sweep"], run=github) == 0
    assert github.answerer_started == [40, 42]
    tired = FakeGitHub(
        {
            40: [
                {
                    "user": {"login": AGENT},
                    "body": QUESTIONS,
                    "created_at": (NOW - timedelta(hours=8)).isoformat(),
                },
                _at(f"{ANSWERER_STARTED} (1/3).", 6),
                _at(f"{ANSWERER_STARTED} (2/3).", 4),
                _at(f"{ANSWERER_STARTED} (3/3).", 2),
            ]
        }
    )
    assert sweep(tired, OWNER, NOW) == 0
    assert tired.answerer_started == []
    assert tired.posted == [(40, ANSWERER_REFUSED)]
    assert "#40" in capsys.readouterr().out


def test_questions_pending_reports_whether_a_claude_run_is_due(capsys: pytest.CaptureFixture[str]):
    # Owner-only [sending] question needs no Claude run.
    tagged = "Answers:\n\n1. Yes (docs/design.md:4).\n\nOwner:\n\n2. [sending] Who clicks it.\n"
    idle = FakeGitHub({40: _left(ROUND, tagged), 41: [_comment(AGENT, QUESTIONS, MINUTES_59)]})
    assert pending(idle, OWNER, NOW) == 0
    assert capsys.readouterr().out.strip() == "false"

    # Stopped coder > 1h old needs Claude.
    due_coder = FakeGitHub({40: [_comment(BOT, ERROR_STOP, HOUR_1_01)]})
    assert main(["pending"], run=due_coder) == 0
    assert capsys.readouterr().out.strip() == "true"

    # Stuck answerer > 1h old needs Claude.
    due_answerer = FakeGitHub({40: [_comment(AGENT, QUESTIONS, HOUR_1_01)]})
    assert main(["pending"], run=due_answerer) == 0
    assert capsys.readouterr().out.strip() == "true"

    # A 4th refusal needs no Claude run.
    stops = [_at(ERROR_STOP, 9), _at(_again(1), 8), _at(ERROR_STOP, 7), _at(_again(2), 6)]
    stops += [_at(ERROR_STOP, 5), _at(_again(3), 4), _at(ERROR_STOP, 2)]
    refused = FakeGitHub({40: stops})
    assert pending(refused, OWNER, NOW) == 0
    assert capsys.readouterr().out.strip() == "false"

    # Failing gh exits non-zero.
    broken = FakeGitHub({40: [_comment(BOT, ERROR_STOP, HOUR_1_01)]}, fail="issue list")
    assert main(["pending"], run=broken) == 1


def test_the_coder_stop_check_ignores_sweep_comments_and_supports_answerer_dispatch():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert "answer" in workflow[True]["workflow_dispatch"]["inputs"]
    steps = _job()["steps"]
    stop = next(s for s in steps if "without a PR or questions" in s.get("name", ""))
    assert 'startswith(\\"Sweep:\\")' in stop["run"]
    ready = next(s for s in steps if s.get("id") == "ready")
    assert "tools/blockers.py check --for-answerer" in ready["run"]


def _job() -> dict[Any, Any]:
    return yaml.safe_load(WORKFLOW.read_text())["jobs"]["code"]


def test_the_coder_and_the_answerer_tag_questions_about_sending():
    agents = [s for s in _job()["steps"] if "claude-code-action" in s.get("uses", "")]
    assert all("`[sending]`" in agent["with"]["prompt"] for agent in agents)
    assert "`Default answers:`" in agents[0]["with"]["prompt"]


def test_the_answerer_runs_after_the_coder_and_restarts_it_once():
    steps = _job()["steps"]
    agents = [s for s in steps if "claude-code-action" in s.get("uses", "")]
    assert len(agents) == 2
    answerer = agents[1]
    assert "steps.after.outputs.next == 'answer'" in answerer["if"]
    tools = answerer["with"]["claude_args"]
    assert "Bash(git" not in tools and "Edit" not in tools  # it only reads and comments
    assert "claude-opus-5-6" in tools and "claude-sonnet-5-6" in tools
    assert "--effort" in tools and "'high'" in tools and "'medium'" in tools
    restart = "\n".join(s.get("run", "") for s in steps[steps.index(answerer) :])
    assert "tools/questions.py next" in restart
    assert "gh workflow run agent-coder.yml" in restart


def test_only_the_owners_comment_on_a_labeled_issue_starts_the_coder():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    assert workflow[True]["issue_comment"] == {"types": ["created"]}  # `on:` is read as True
    job = _job()
    assert "github.event.sender.login == github.repository_owner" in job["if"]
    assert "!github.event.issue.pull_request" in job["if"]
    ready = next(s for s in job["steps"] if s.get("id") == "ready")
    assert "tools/questions.py next" in ready["run"]


FAKE_GH = Path(__file__).parent / "fixtures/fake_gh.py"


class ReadyStep:
    """Runs the coder's `ready` step as GitHub runs it, against a fake `gh` on PATH.

    Called with the event and the issue's comments, it returns the step's exit code, whether
    it starts the coder (`go=true`), and the comments it posted.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.dir = tmp_path
        (tmp_path / "bin").mkdir()
        gh = tmp_path / "bin/gh"
        gh.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{FAKE_GH}" "$@"\n')
        gh.chmod(0o755)
        step = next(s for s in _job()["steps"] if s.get("id") == "ready")
        (tmp_path / "step.sh").write_text(step["run"])

    def __call__(
        self,
        event: str,
        comments: list[dict[str, Any]],
        pr: bool = False,
        fail: bool = False,
    ) -> tuple[int, bool, list[str]]:
        state = {"issue": 40, "comments": comments, "branch": True, "pr": pr, "fail": fail}
        (self.dir / "gh.json").write_text(json.dumps({**state, "calls": [], "posted": []}))
        (self.dir / "output").write_text("")
        env = {
            **os.environ,
            "PATH": f"{self.dir / 'bin'}{os.pathsep}{os.environ['PATH']}",
            "FAKE_GH": str(self.dir / "gh.json"),
            "GITHUB_OUTPUT": str(self.dir / "output"),
            "ISSUE": "40",
            "EVENT": event,
        }
        shell = ["bash", "-e", str(self.dir / "step.sh")]  # a `run:` step with no `shell:`
        done = subprocess.run(shell, cwd=WORKFLOW.parents[2], env=env, capture_output=True)
        go = "go=true" in (self.dir / "output").read_text().splitlines()
        return done.returncode, go, self._state()["posted"]

    def calls(self) -> list[list[str]]:
        return self._state()["calls"]

    def _state(self) -> dict[str, Any]:
        return json.loads((self.dir / "gh.json").read_text())


@pytest.fixture
def ready_step(tmp_path: Path) -> ReadyStep:
    return ReadyStep(tmp_path)


ASKED = [_comment(AGENT, QUESTIONS)]  # the coder pushed its branch, then asked


def test_a_start_refused_as_already_started_says_so_once_but_never_to_an_owner_comment(
    ready_step: ReadyStep,
):
    refused = ["Coder: not started: already started"]
    assert ready_step("workflow_dispatch", ASKED) == (0, False, refused)
    assert ready_step("issues", ASKED) == (0, False, refused)  # the owner added the label
    assert ready_step("issue_comment", REPLIED, pr=True) == (0, False, [])
    go_on = [*ASKED, _comment(OWNER, "Go on.")]
    assert ready_step("issue_comment", go_on, pr=True) == (0, False, [])
    assert ready_step("workflow_dispatch", REPLIED) == (0, True, [])


def test_a_failing_comment_fails_the_step_and_starts_nothing(ready_step: ReadyStep):
    code, go, posted = ready_step("workflow_dispatch", ASKED, fail=True)
    assert (code != 0, go, posted) == (True, False, [])
    refused = ["issue", "comment", "40", "--body", "Coder: not started: already started"]
    assert refused in ready_step.calls()


def test_the_answerer_never_leaves_a_step_to_the_owner_outside_owner():
    answerer = [s for s in _job()["steps"] if "claude-code-action" in s.get("uses", "")][1]
    assert "goes under `Owner:`, never in an answer" in answerer["with"]["prompt"]


def test_the_coder_may_run_the_shell_commands_its_runs_lost_turns_on():
    """Each part of `cd frontend && npx vitest run | tail` is checked alone (issue 470)."""
    coder = next(s for s in _job()["steps"] if "claude-code-action" in s.get("uses", ""))
    words = shlex.split(coder["with"]["claude_args"])
    allowed = set(words[words.index("--allowedTools") + 1].split(","))
    for command in [
        "cd",
        "python3",
        "npm",
        "npx vitest",
        "grep",
        "sed",
        "head",
        "tail",
        "cat",
        "ls",
        "echo",
        "rm",
        "mkdir",
        "printf",
        "printenv",
    ]:
        assert f"Bash({command}:*)" in allowed
    assert "never shell redirections or heredocs" in coder["with"]["prompt"]
