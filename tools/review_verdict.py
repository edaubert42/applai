"""Fail a reviewer run that posted no verdict, so the sweep reruns it (#835).

A run can end green without a `Verdict:` comment (#829: 2 turns, nothing posted). Green, it would
count as a review (tools/review_scope.py) and the head would never get a verdict, which auto-merge
needs (ADR 0015). Only a `Verdict:` by the reviewer's login posted since this run started counts.
Its failure prints how the agent ended (tools/run_report.py).

Usage: python3 tools/review_verdict.py PR STARTED EXECUTION_FILE
"""

import argparse
import subprocess
import sys
from collections.abc import Sequence

from lesson import REVIEWER, Run, by_login, gh_list
from run_report import report


def main(argv: Sequence[str] | None = None, run: Run = subprocess.run) -> int:
    parser = argparse.ArgumentParser(description="Fail a reviewer run that posted no verdict.")
    parser.add_argument("pr", type=int)
    parser.add_argument("started", help="when this run started, UTC, as GitHub writes times")
    parser.add_argument("execution_file")
    args = parser.parse_args(argv)
    if any(
        by_login(c, REVIEWER)
        and (c["body"] or "").startswith("Verdict:")
        and c["created_at"] >= args.started
        for c in gh_list(run, f"issues/{args.pr}/comments")
    ):
        print("Verdict posted.")
        return 0
    ended = report(args.execution_file).splitlines()[0]
    print(f"The reviewer posted no verdict on #{args.pr}. {ended}")
    return 1


if __name__ == "__main__":
    sys.exit(main())
