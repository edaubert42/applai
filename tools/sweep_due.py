"""Whether a sweep started by activity runs: not when the sweep swept less than 10 minutes ago.

agent-sweep.yml also starts after each run of CI and of the agents, many times an hour, because
GitHub often skips its cron. Only runs whose `sweep` job ran count: a run that skipped itself
does not, so a steady stream of events never holds the sweep back for good.

Usage:
  python3 tools/sweep_due.py <current run id>    prints `true` or `false`
"""

import argparse
import json
import subprocess
import sys
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

Run = Callable[..., subprocess.CompletedProcess[str]]

GAP = timedelta(minutes=10)
WORKFLOW = "agent-sweep.yml"
JOB = "sweep"
SWEPT = ("success", "failure")  # a skipped or cancelled `sweep` job did not sweep


def _lines(run: Run, jq: str, path: str) -> list[dict[str, object]]:
    # One item per line: `--slurp` is missing from older gh versions.
    done = run(["gh", "api", "--paginate", "--jq", jq, path], capture_output=True, text=True)
    done.check_returncode()
    return [json.loads(line) for line in done.stdout.splitlines()]


def due(run: Run, current: int, now: datetime) -> int:
    """Print `false` when another run swept in the last 10 minutes, else `true`."""
    since = quote(">=" + (now - GAP).strftime("%Y-%m-%dT%H:%M:%SZ"), safe="")
    path = (
        f"repos/{{owner}}/{{repo}}/actions/workflows/{WORKFLOW}/runs?created={since}&per_page=100"
    )
    try:
        for found in _lines(run, ".workflow_runs[]", path):
            if found["id"] == current or found.get("conclusion") not in SWEPT:
                continue
            jobs = _lines(
                run, ".jobs[]", f"repos/{{owner}}/{{repo}}/actions/runs/{found['id']}/jobs"
            )
            if any(j.get("name") == JOB and j.get("conclusion") in SWEPT for j in jobs):
                print("false")
                return 0
    except subprocess.CalledProcessError as error:
        print(
            f"Sweep runs: gh failed ({error.returncode}); the next event tries again",
            file=sys.stderr,
        )
        return 1
    print("true")
    return 0


def main(argv: Sequence[str] | None = None, run: Run = subprocess.run) -> int:
    parser = argparse.ArgumentParser(description="Whether a sweep started by activity runs.")
    parser.add_argument("current", type=int, help="this run's id, never its own last sweep")
    args = parser.parse_args(argv)
    return due(run, args.current, datetime.now(UTC))


if __name__ == "__main__":
    sys.exit(main())
