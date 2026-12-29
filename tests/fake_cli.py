"""A fake `claude` command line and the reply it prints, for the tests that run an agent."""

import json
import sys
from pathlib import Path
from typing import Any

OUTPUT = {"score": 4, "reasons": ["Lyon", "data engineering"]}


# Stands for `claude`: records its arguments, stdin and environment, then does what
# scenario.json says.
FAKE_CLI = """\
import json, os, signal, sys, time
from pathlib import Path

here = Path(__file__).parent
scenario = json.loads((here / "scenario.json").read_text())
if scenario.get("stubborn"):
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
call = {"argv": sys.argv[1:], "stdin": sys.stdin.read(), "env": dict(os.environ),
        "cwd": os.getcwd()}
(here / "calls").mkdir(exist_ok=True)
(here / "calls" / f"{os.getpid()}.json").write_text(json.dumps(call))
if scenario.get("hold"):
    while not (here / "release" / str(os.getpid())).exists():
        time.sleep(0.02)
time.sleep(scenario.get("sleep", 0))
print(call["stdin"], file=sys.stderr)  # a CLI's error may well quote its input
print(scenario["stdout"])
sys.exit(scenario.get("exit_code", 0))
"""


def cli_reply(structured_output: object = OUTPUT, **changes: Any) -> str:
    """What `claude -p --output-format json --json-schema` prints, trimmed to what is read."""
    reply: dict[str, Any] = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "duration_ms": 2345,
        "result": "",
        "structured_output": structured_output,
        "total_cost_usd": 0.0123,
        "usage": {
            "input_tokens": 100,
            "cache_creation_input_tokens": 20,
            "cache_read_input_tokens": 3,
            "output_tokens": 45,
        },
        "modelUsage": {
            "claude-haiku-5-5": {"inputTokens": 123, "outputTokens": 45, "costUSD": 0.0123}
        },
    }
    return json.dumps(reply | changes)


class FakeCLI:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.executable = directory / "claude"
        self.executable.write_text(f"#!{sys.executable}\n{FAKE_CLI}")
        self.executable.chmod(0o755)
        self.will(stdout=cli_reply())

    def will(self, **scenario: Any) -> None:
        (self.directory / "scenario.json").write_text(json.dumps(scenario))

    def calls(self) -> list[dict[str, Any]]:
        return [json.loads(p.read_text()) for p in (self.directory / "calls").glob("*.json")]

    def started(self) -> list[str]:
        return [p.stem for p in (self.directory / "calls").glob("*.json")]

    def release(self, pid: str) -> None:
        (self.directory / "release").mkdir(exist_ok=True)
        (self.directory / "release" / pid).touch()
