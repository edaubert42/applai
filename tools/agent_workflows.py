"""Fail when a PR from an `agent/*` branch changes a file under .github/workflows/.

Agents may not touch the workflows that run them (CLAUDE.md, security); the owner's branches may.

Usage: python3 tools/agent_workflows.py HEAD_BRANCH [BASE]   (default origin/main; HEAD^1 in CI)
"""

import subprocess
import sys

WORKFLOWS = ".github/workflows/"


def main(argv: list[str]) -> int:
    branch, base = argv[0], argv[1] if len(argv) > 1 else "origin/main"
    if not branch.startswith("agent/"):
        return 0
    cmd = ["git", "diff", "--name-only", "--no-renames", f"{base}...HEAD"]
    names = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    touched = [p for p in names.splitlines() if p.startswith(WORKFLOWS)]
    if touched:
        print(f"An agent branch changed {', '.join(touched)}; agents may not edit workflows.")
        print("Remove that change from the PR and say in a comment what the owner should add.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
