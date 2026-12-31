"""Warn when a PR changes more lines than CLAUDE.md asks for, fail far above or on `# fmt: skip`.

Counts added plus deleted lines between BASE and HEAD, tests (`tests/`, `*.test.*`) and
everything else apart, each against its own limit; lock files are generated and not counted.
Over a limit it warns, and the reviewer refuses the lines the issue does not ask for; above
CEILING times a limit it fails (ADR 0029).
A line deleted in one file and added unchanged (leading and trailing spaces apart) in another
is moved, not changed: it is not counted. Blank lines and lines without a letter or a digit
(`)`, `},`) never match.
A PR that adds more lines ending in `# fmt: skip` than it removes fails too: such a line hides
code from the formatter. The owner's `big-ok` label skips the check (see the `size` job in ci.yml).

Usage: python tools/pr_size.py [BASE]   (default origin/main)
"""

import fnmatch
import re
import subprocess
import sys
from collections.abc import Iterator

CODE_LIMIT = 200
TEST_LIMIT = 400
CEILING = 5  # Times a limit; above it, only the owner's `big-ok` passes (ADR 0029).
IGNORED = {"uv.lock", "frontend/package-lock.json"}
SKIP_MARKER = "# fmt: " + "skip"  # Split so that this file has no such line of its own.


def _git_diff(base: str, *options: str) -> str:
    return subprocess.run(
        ["git", "diff", *options, f"{base}...HEAD"], check=True, capture_output=True, text=True
    ).stdout


def is_test(path: str) -> bool:
    return path.startswith("tests/") or "/tests/" in path or fnmatch.fnmatch(path, "*.test.*")


def _diff_lines(base: str) -> Iterator[tuple[str, str, str]]:
    """Each added or deleted line of the diff, as (path, "+" or "-", text)."""
    path = ""
    in_header = False
    for line in _git_diff(base, "-U0", "--no-color").splitlines():
        if match := re.match(r"diff --git a/.* b/(.*)$", line):
            path, in_header = match.group(1), True
        elif line.startswith("@@"):
            in_header = False
        elif not in_header and line[:1] in "+-":
            yield path, line[0], line[1:]


def moved_lines(base: str) -> tuple[int, int]:
    """The lines of code and of tests, deleted and added, that moved unchanged between files."""
    texts: dict[tuple[bool, str], dict[str, list[int]]] = {}  # (is test, text) -> path -> [-, +]
    for path, sign, text in _diff_lines(base):
        text = text.strip()
        if path not in IGNORED and re.search(r"\w", text):
            per_path = texts.setdefault((is_test(path), text), {})
            per_path.setdefault(path, [0, 0])[sign == "+"] += 1
    moved = [0, 0]
    for (test, _), per_path in texts.items():
        deleted = sum(d for d, _ in per_path.values())
        added = sum(a for _, a in per_path.values())
        busiest = max(d + a for d, a in per_path.values())  # Its lines match nothing of its own.
        moved[test] += 2 * min(deleted, added, deleted + added - busiest)
    return moved[0], moved[1]


def changed_lines(base: str) -> tuple[int, int]:
    """The changed lines of code and of tests, the lines moved unchanged left out."""
    code = tests = 0
    for line in _git_diff(base, "--numstat").splitlines():
        added, deleted, path = line.split("\t", 2)
        if path in IGNORED or added == "-":  # "-" marks a binary file.
            continue
        if is_test(path):
            tests += int(added) + int(deleted)
        else:
            code += int(added) + int(deleted)
    moved_code, moved_tests = moved_lines(base)
    return code - moved_code, tests - moved_tests


def new_fmt_skips(base: str) -> list[str]:
    """The files that gain `# fmt: skip` lines, when the diff as a whole adds more than it removes.

    The balance is over the whole diff, so moving a line from one file to another is no gain.
    """
    balance: dict[str, int] = {}
    for path, sign, text in _diff_lines(base):
        if text.rstrip().endswith(SKIP_MARKER):
            balance[path] = balance.get(path, 0) + (1 if sign == "+" else -1)
    if sum(balance.values()) <= 0:
        return []
    return sorted(path for path, gain in balance.items() if gain > 0)


def main(argv: list[str]) -> int:
    base = argv[0] if argv else "origin/main"
    code, tests = changed_lines(base)
    skips = new_fmt_skips(base)
    times = max(code / CODE_LIMIT, tests / TEST_LIMIT)
    if times > 1:
        warning = "" if times > CEILING else "::warning::"
        print(
            f"{warning}PR size: code {code} changed lines, limit {CODE_LIMIT}; "
            f"tests {tests} changed lines, limit {TEST_LIMIT} "
            "(lock files and lines moved unchanged between files not counted)."
        )
        print("Remove every line the issue does not ask for.")
    if times > CEILING:
        print(f"Above {CEILING} times a limit: split it, or the owner labels the PR `big-ok`.")
    if skips:
        files = ", ".join(skips)
        print(f"PR adds `{SKIP_MARKER}` lines, which hide code from the formatter: {files}.")
        print("Remove them, or the owner labels the PR `big-ok`.")
    return 1 if times > CEILING or skips else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
