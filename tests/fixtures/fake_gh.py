"""Stands in for the `gh` command when a test runs a workflow step's shell (the network).

Serves one open issue, labeled `ready-for-agent` by the owner and blocked by nothing, from the
JSON file named by FAKE_GH: its comments, whether the coder pushed its branch, whether that
branch has an open PR. Records each call and each comment posted in the same file; posting
fails when the file says so, as during an API outage. Any other call fails.
"""

import json
import os
import sys
from pathlib import Path


def _lines(items: list[object]) -> str:
    return "".join(f"{json.dumps(item)}\n" for item in items)  # as `--jq .[]` prints them


def main(args: list[str]) -> int:
    path = Path(os.environ["FAKE_GH"])
    state = json.loads(path.read_text())
    state["calls"].append(args)
    number = state["issue"]
    issue = f"repos/{{owner}}/{{repo}}/issues/{number}"
    prefix = f"agent/issue-{number}-"
    branch = f"{prefix}pages"
    out, code = "", 0
    match args:
        case ["api", "--paginate", "--jq", ".[]", p] if p == f"{issue}/comments?per_page=100":
            out = _lines(state["comments"])
        case ["api", "--paginate", "--jq", ".[]", p] if p == f"{issue}/events?per_page=100":
            owner = os.environ["GITHUB_REPOSITORY_OWNER"]
            label = {"name": "ready-for-agent"}
            out = _lines([{"event": "labeled", "actor": {"login": owner}, "label": label}])
        case ["api", p] if p == issue:
            out = json.dumps({"state": "open", "body": "## Blocked by\n\nNone.\n"})
        case ["api", p] if p == f"repos/{{owner}}/{{repo}}/git/matching-refs/heads/{prefix}":
            out = json.dumps([{"ref": f"refs/heads/{branch}"}] if state["branch"] else [])
        case ["pr", "list", "--head", b, "--state", "open", "--json", "number"] if b == branch:
            out = json.dumps([{"number": 7}] if state["pr"] else [])
        case ["issue", "view", n, "--json", "labels", "--jq", _] if n == str(number):
            out = "true\n"
        case ["issue", "comment", n, "--body", body] if n == str(number):
            if state["fail"]:
                print("HTTP 502", file=sys.stderr)
                code = 1
            else:
                state["posted"].append(body)
        case _:
            print(f"fake gh: unexpected call {args}", file=sys.stderr)
            code = 2
    path.write_text(json.dumps(state))
    sys.stdout.write(out)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
