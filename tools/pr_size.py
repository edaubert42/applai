"""Fail when a PR changes more lines than CLAUDE.md allows, or adds a `# fmt: skip` line.

Counts added plus deleted lines between BASE and HEAD, tests (`tests/`, `*.test.*`) and
everything else apart, each against its own limit; lock files are generated and not counted.
A PR that adds more lines ending in `# fmt: skip` than it removes fails too: such a line hides
code from the formatter. The owner's `big-ok` label skips the check (see the `size` job in ci.yml).

Usage: python tools/pr_size.py [BASE]   (default origin/main)
"""

import fnmatch
import re
import subprocess
import sys

CODE_LIMIT = 200
TEST_LIMIT = 400
IGNORED = {"uv.lock", "frontend/package-lock.json"}
SKIP_MARKER = "# fmt: " + "skip"  # Split so that this file has no such line of its own.


def _git_diff(base: str, *options: str) -> str:
    return subprocess.run(
        ["git", "diff", *options, f"{base}...HEAD"], check=True, capture_output=True, text=True
    ).stdout


def is_test(path: str) -> bool:
    return path.startswith("tests/") or "/tests/" in path or fnmatch.fnmatch(path, "*.test.*")


def changed_lines(base: str) -> tuple[int, int]:
    """The changed lines of code and of tests."""
    code = tests = 0
    for line in _git_diff(base, "--numstat").splitlines():
        added, deleted, path = line.split("\t", 2)
        if path in IGNORED or added == "-":  # "-" marks a binary file.
            continue
        if is_test(path):
            tests += int(added) + int(deleted)
        else:
            code += int(added) + int(deleted)
    return code, tests


def new_fmt_skips(base: str) -> list[str]:
    """The files that gain `# fmt: skip` lines, when the diff as a whole adds more than it removes.

    The balance is over the whole diff, so moving a line from one file to another is no gain.
    """
    balance: dict[str, int] = {}
    path = ""
    in_header = False
    for line in _git_diff(base, "-U0", "--no-color").splitlines():
        if match := re.match(r"diff --git a/.* b/(.*)$", line):
            path, in_header = match.group(1), True
        elif line.startswith("@@"):
            in_header = False
        elif not in_header and line[:1] in "+-" and line[1:].rstrip().endswith(SKIP_MARKER):
            balance[path] = balance.get(path, 0) + (1 if line[0] == "+" else -1)
    if sum(balance.values()) <= 0:
        return []
    return sorted(path for path, gain in balance.items() if gain > 0)


def main(argv: list[str]) -> int:
    base = argv[0] if argv else "origin/main"
    code, tests = changed_lines(base)
    skips = new_fmt_skips(base)
    if code > CODE_LIMIT or tests > TEST_LIMIT:
        print(
            f"PR size: code {code} changed lines, limit {CODE_LIMIT}; "
            f"tests {tests} changed lines, limit {TEST_LIMIT} (lock files not counted)."
        )
        print("Split the work into smaller issues, or the owner labels the PR `big-ok`.")
    if skips:
        files = ", ".join(skips)
        print(f"PR adds `{SKIP_MARKER}` lines, which hide code from the formatter: {files}.")
        print("Remove them, or the owner labels the PR `big-ok`.")
    return 1 if (code > CODE_LIMIT or tests > TEST_LIMIT or skips) else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
