"""Say what the reviewer reads: the whole PR, only what changed since its last review, or nothing.

`full`: no earlier review, or its commit is unknown. `skip`: no commit since (a run on a head
already reviewed, after a description edit). `delta`: anything else, `Fix CI:` repairs and
merges of main included, so the PR's head always gets a verdict (ADR 0015).

Usage: python tools/review_scope.py PREVIOUS HEAD   (PREVIOUS may be empty)
"""

import subprocess
import sys


def scope(previous: str, head: str) -> str:
    if not previous:
        return "full"
    log = subprocess.run(["git", "rev-list", f"{previous}..{head}"], capture_output=True, text=True)
    if log.returncode != 0:  # the reviewed commit is not in this history
        return "full"
    return "delta" if log.stdout.strip() else "skip"


def main(argv: list[str]) -> int:
    print(scope(argv[0], argv[1]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
