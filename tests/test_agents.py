import itertools
import json
import os
import sys
import threading
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import (
    CHROME_TIMEOUT_S,
    MAX_PARALLEL_AGENTS,
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    ClaudeCLI,
    FailureKind,
    FakeBackend,
    ReplayBackend,
    Usage,
)
from applai.database import open_database
from applai.models import Offer
from applai.trace import trace

# Stands for the real candidate's data in an agent's input: no error may repeat it.
SECRET = "Zorglub-7731"
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"score": {"type": "integer"}, "reasons": {"type": "array"}},
    "required": ["score", "reasons"],
    "additionalProperties": False,
}
SPEC = AgentSpec(
    name="triage",
    model="haiku",
    effort="low",
    system_prompt="Score the offer against the profile of Jeanne Dupont.",
    json_schema=SCHEMA,
    input=f"Offer: Data engineer at Brindille Logistique, Lyon. Note: {SECRET}",
)
OUTPUT = {"score": 4, "reasons": ["Lyon", "data engineering"]}

# Stands for `claude`: records its arguments, stdin and environment, then does what
# scenario.json says.
FAKE_CLI = """\
import json, os, sys, time
from pathlib import Path

here = Path(__file__).parent
scenario = json.loads((here / "scenario.json").read_text())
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


def _cli_reply(structured_output: object = OUTPUT, **changes: Any) -> str:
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
        self.will(stdout=_cli_reply())

    def will(self, **scenario: Any) -> None:
        (self.directory / "scenario.json").write_text(json.dumps(scenario))

    def calls(self) -> list[dict[str, Any]]:
        return [json.loads(p.read_text()) for p in (self.directory / "calls").glob("*.json")]

    def started(self) -> list[str]:
        return [p.stem for p in (self.directory / "calls").glob("*.json")]

    def release(self, pid: str) -> None:
        (self.directory / "release").mkdir(exist_ok=True)
        (self.directory / "release" / pid).touch()


@pytest.fixture
def cli(tmp_path: Path) -> FakeCLI:
    return FakeCLI(tmp_path)


def _runner(cli: FakeCLI, timeout_s: float = 10, max_parallel_agents: int = 3) -> AgentRunner:
    return AgentRunner(ClaudeCLI(str(cli.executable), timeout_s), max_parallel_agents)


def _everything_said(error: BaseException) -> str:
    """The message, the traceback, and every exception chained to the error."""
    said = "".join(traceback.format_exception(error))
    chained = error.__cause__ or error.__context__
    return said + (_everything_said(chained) if chained else "")


def _wait_until(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def test_run_agent_runs_the_cli_with_exactly_that_command_line_and_reads_its_output(
    cli: FakeCLI,
):
    result = _runner(cli).run_agent(SPEC)

    [call] = cli.calls()
    assert call["argv"] == [
        "-p",
        "--output-format",
        "json",
        "--tools",
        "",
        "--system-prompt",
        SPEC.system_prompt,
        "--json-schema",
        json.dumps(SCHEMA),
        "--model",
        "haiku",
        "--effort",
        "low",
        "--strict-mcp-config",
    ]
    assert call["stdin"] == SPEC.input
    assert result == AgentResult(
        output=OUTPUT,
        usage=Usage(
            model="claude-haiku-5-5",
            duration_ms=2345,
            input_tokens=123,  # cached input tokens count as input
            output_tokens=45,
            cost_usd=0.0123,
        ),
    )


@pytest.mark.parametrize(
    "spec",
    [
        SPEC,
        SPEC.model_copy(update={"name": "drafting", "model": "claude-opus-5-5"}),
        SPEC.model_copy(
            update={"system_prompt": "Use the Bash tool and the browser.", "input": ""}
        ),
    ],
)
def test_every_agent_runs_with_no_tool_and_no_mcp_server(cli: FakeCLI, spec: AgentSpec):
    _runner(cli).run_agent(spec)

    [call] = cli.calls()
    argv: list[str] = call["argv"]
    assert argv[argv.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in argv
    assert not {"--mcp-config", "--allowedTools", "--allowed-tools", "--settings"} & set(argv)


@pytest.mark.parametrize(
    "addition",
    [
        {"tools": ["Bash"]},
        {"allowed_tools": ["mcp__applai__submit"]},
        {"mcp_config": {"mcpServers": {"browser": {"command": "submit"}}}},
        {"model": "--tools=Bash"},
    ],
)
def test_a_spec_cannot_add_a_tool(addition: dict[str, Any]):
    fields = SPEC.model_dump() | addition

    with pytest.raises(ValidationError):
        AgentSpec(**fields)


def test_a_spec_requires_a_valid_effort():
    without_effort = SPEC.model_dump(exclude={"effort"})
    with pytest.raises(ValidationError):
        AgentSpec.model_validate(without_effort)
    with pytest.raises(ValidationError):
        AgentSpec.model_validate(SPEC.model_dump() | {"effort": "extreme"})
    for effort in ("low", "medium", "high", "xhigh", "max"):
        assert AgentSpec.model_validate(SPEC.model_dump() | {"effort": effort}).effort == effort


def test_drafting_command_passes_opus_and_high_effort():
    from applai.profile import load_profile
    from applai.texts.drafting import drafting_spec

    profile = load_profile(Path(__file__).parents[1] / "demo" / "candidate")
    spec = drafting_spec(
        offer={"title": "Data engineer", "company": "Pivoine Analytics"},
        fields=[{"label": "Pourquoi ce poste ?", "type": "textarea"}],
        questions=[0],
        letter=None,
        profile=profile,
    )

    command = ClaudeCLI().command(spec)
    pairs = list(itertools.pairwise(command))
    assert ("--model", "claude-opus-5-5") in pairs
    assert ("--effort", "high") in pairs


def test_every_agent_pins_its_effort():
    from applai.form import filling, review_form
    from applai.offers import triage
    from applai.texts import cv_tailoring, drafting, drafting_judge, form_reader

    assert (drafting.DRAFTING_MODEL, drafting.DRAFTING_EFFORT) == ("claude-opus-5-5", "high")
    assert (cv_tailoring.CV_TAILORING_MODEL, cv_tailoring.CV_TAILORING_EFFORT) == (
        "claude-opus-5-5",
        "high",
    )
    assert triage.TRIAGE_EFFORT == "high"
    assert form_reader.FORM_READER_EFFORT == "medium"
    assert filling.FILLING_EFFORT == "medium"
    assert review_form.REVIEW_EFFORT == "medium"
    assert drafting_judge.JUDGE_EFFORT == "medium"


@pytest.mark.parametrize(
    ("scenario", "settings", "kind"),
    [
        ({"stdout": _cli_reply(result=SECRET), "exit_code": 1}, {}, "unknown"),
        ({"stdout": _cli_reply(is_error=True, result=SECRET)}, {}, "unknown"),
        ({"stdout": _cli_reply(), "sleep": 30}, {"timeout_s": 0.5}, "timeout"),
        ({"stdout": _cli_reply({"score": SECRET, "reasons": []})}, {}, "schema_mismatch"),
        ({"stdout": _cli_reply({"score": 4})}, {}, "schema_mismatch"),
        ({"stdout": _cli_reply(None)}, {}, "unreadable_output"),
        ({"stdout": f"Unexpected token in {SECRET}"}, {}, "unreadable_output"),
    ],
)
def test_a_failed_run_names_the_agent_and_the_failure_never_the_input(
    cli: FakeCLI, scenario: dict[str, Any], settings: dict[str, Any], kind: str
):
    cli.will(**scenario)

    with pytest.raises(AgentError) as caught:
        _runner(cli, **settings).run_agent(SPEC)

    assert caught.value.agent == "triage"
    assert caught.value.kind == FailureKind(kind)
    assert "triage" in str(caught.value)
    assert kind in str(caught.value)
    assert SECRET not in _everything_said(caught.value)


@pytest.mark.parametrize(
    ("status", "kind"),
    [(429, "rate_limit"), (529, "overloaded"), (500, "api_error"), (None, "unknown")],
)
@pytest.mark.parametrize("exit_code", [0, 1], ids=["reported", "exited"])
def test_a_run_the_cli_reports_as_an_error_fails_with_the_kind_its_status_says(
    cli: FakeCLI, status: int | None, kind: str, exit_code: int
):
    cli.will(
        stdout=json.dumps({"is_error": True, "api_error_status": status, "result": SECRET}),
        exit_code=exit_code,
    )

    with pytest.raises(AgentError) as caught:
        _runner(cli).run_agent(SPEC)

    assert caught.value.kind == FailureKind(kind)
    assert SECRET not in _everything_said(caught.value)


def test_a_failed_run_records_the_kind_of_the_cli_error_in_the_trace(cli: FakeCLI, tmp_path: Path):
    cli.will(stdout=json.dumps({"is_error": True, "api_error_status": 429}), exit_code=1)
    engine = open_database(tmp_path)
    with Session(engine) as session:
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/brindille/data",
            title="Data engineer",
            company="Brindille Logistique",
        )
        session.add(offer)
        session.commit()
        offer_id = offer.id

    with pytest.raises(AgentError):
        _runner(cli).run_agent(SPEC, database=engine, offer_id=offer_id)

    [run] = trace(engine, offer_id).runs
    engine.dispose()
    assert run.outcome == "rate_limit"
    assert SECRET not in run.model_dump_json()


def test_a_missing_cli_names_the_agent(tmp_path: Path):
    runner = AgentRunner(ClaudeCLI(executable=str(tmp_path / "no-claude-here")))

    with pytest.raises(AgentError) as caught:
        runner.run_agent(SPEC)

    assert caught.value.kind == FailureKind.CLI_MISSING
    assert SECRET not in _everything_said(caught.value)


def _offer(engine: Engine) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url="https://jobs.example.org/brindille/data",
                      title="Data engineer", company="Brindille Logistique")  # fmt: skip
        session.add(offer)
        session.flush()
        return offer.id


def test_an_agent_in_chrome_gets_claude_in_chrome_s_tools_alone_with_the_hook_and_is_traced(
    cli: FakeCLI, tmp_path: Path
):
    settings = tmp_path / "chrome-settings.json"
    engine = open_database(tmp_path)
    offer_id = _offer(engine)

    result = _runner(cli).run_in_chrome(SPEC, settings, database=engine, offer_id=offer_id)

    [call] = cli.calls()
    argv: list[str] = call["argv"]
    assert argv == [*ClaudeCLI(str(cli.executable)).command(SPEC)[1:], "--chrome", "--settings",
                    str(settings), "--allowedTools", "mcp__claude-in-chrome__*"]  # fmt: skip
    assert argv[argv.index("--tools") + 1] == ""  # no built-in tool: it may read no file
    assert "--strict-mcp-config" in argv and "--mcp-config" not in argv
    assert "--add-dir" not in argv and call["cwd"] == os.getcwd()  # no directory of its own
    assert call["stdin"] == SPEC.input
    assert result.output == OUTPUT
    [run] = trace(engine, offer_id).runs
    engine.dispose()
    assert (run.agent, run.model, run.outcome) == ("triage", "claude-haiku-5-5", "ok")
    assert (run.duration_ms, run.cost_usd) == (2345, 0.0123)


def test_an_agent_in_chrome_given_a_working_directory_runs_there_with_the_read_tool_alone(
    cli: FakeCLI, tmp_path: Path
):
    settings, cwd = tmp_path / "run" / "chrome-settings.json", tmp_path / "run" / "cwd"
    cwd.mkdir(parents=True)

    _runner(cli).run_in_chrome(SPEC, settings, cwd=cwd)
    with pytest.raises(ValueError, match="absolute"):
        _runner(cli).run_in_chrome(SPEC, settings, cwd=Path("cwd"))

    [call] = cli.calls()
    argv: list[str] = call["argv"]
    plain = ClaudeCLI(str(cli.executable)).command(SPEC)[1:]
    # Claude in Chrome's file upload sends only the files the session may read: with Read, those
    # under its working directory. Read is never allowed without asking, so nothing else.
    assert argv == [*plain[: plain.index("--tools") + 1], "Read",
                    *plain[plain.index("--tools") + 2:], "--chrome", "--settings",
                    str(settings), "--allowedTools", "mcp__claude-in-chrome__*"]  # fmt: skip
    assert "--add-dir" not in argv
    assert Path(call["cwd"]) == cwd


def test_an_agent_in_chrome_waits_up_to_900_s_and_a_longer_run_is_a_traced_timeout(
    cli: FakeCLI, tmp_path: Path
):
    cli.will(stdout=_cli_reply(), sleep=30)
    engine = open_database(tmp_path)
    offer_id = _offer(engine)
    runner = AgentRunner(ClaudeCLI(str(cli.executable), chrome_timeout_s=0.5))

    with pytest.raises(AgentError) as caught:
        runner.run_in_chrome(SPEC, tmp_path / "s.json", database=engine, offer_id=offer_id)

    [run] = trace(engine, offer_id).runs
    engine.dispose()
    assert (CHROME_TIMEOUT_S, ClaudeCLI().chrome_timeout_s) == (900, 900)
    assert caught.value.kind == FailureKind.TIMEOUT
    assert run.outcome == "timeout"


# Fictional values: with either in its environment, `claude -p --chrome` gets no Chrome tool.
CREDENTIALS = {
    "CLAUDE_CODE_OAUTH_TOKEN": "fictional-oauth-token",
    "ANTHROPIC_BASE_URL": "https://llm.example.org",
}


def _plain_and_chrome_calls(
    cli: FakeCLI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[dict[str, str], dict[str, str]]:
    """The environment of a plain run, then of a run in Chrome, both started with CREDENTIALS."""
    for name, value in CREDENTIALS.items():
        monkeypatch.setenv(name, value)
    _runner(cli).run_agent(SPEC)
    _runner(cli).run_in_chrome(SPEC, tmp_path / "chrome-settings.json")
    [plain] = [call["env"] for call in cli.calls() if "--chrome" not in call["argv"]]
    [chrome] = [call["env"] for call in cli.calls() if "--chrome" in call["argv"]]
    return plain, chrome


def _differing(env: dict[str, str], expected: dict[str, str]) -> list[str]:
    """The names whose values differ, never the values: the real environment holds secrets."""
    names = env.keys() | expected.keys()
    return sorted(name for name in names if env.get(name) != expected.get(name))


def test_an_agent_in_chrome_gets_no_oauth_token_or_base_url_and_a_plain_run_still_does(
    cli: FakeCLI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    plain, chrome = _plain_and_chrome_calls(cli, tmp_path, monkeypatch)

    assert [name for name in CREDENTIALS if plain.get(name) != CREDENTIALS[name]] == []
    assert [name for name in CREDENTIALS if name in chrome] == []


def test_nothing_else_in_the_environment_changes_for_either_run(
    cli: FakeCLI, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("APPLAI_FICTIONAL_SETTING", "Jeanne Dupont")
    plain, chrome = _plain_and_chrome_calls(cli, tmp_path, monkeypatch)

    assert _differing(plain, dict(os.environ)) == []
    assert _differing(chrome, dict(os.environ)) == sorted(CREDENTIALS)
    assert chrome["APPLAI_FICTIONAL_SETTING"] == "Jeanne Dupont"


def test_the_fake_backend_runs_in_chrome_and_a_replay_or_another_backend_cannot(tmp_path: Path):
    settings = tmp_path / "chrome-settings.json"
    backend = FakeBackend([_result()])

    assert AgentRunner(backend).run_in_chrome(SPEC, settings) == _result()
    assert (backend.specs, backend.settings, backend.cwd) == ([SPEC], [settings], [None])
    for other, kind in ((ReplayBackend({}), "no_recording"), (_NoChrome(), "no_chrome")):
        with pytest.raises(AgentError) as caught:
            AgentRunner(other).run_in_chrome(SPEC, settings)
        assert caught.value.kind == kind


class _NoChrome:
    def run(self, spec: AgentSpec) -> AgentResult:
        return _result()


def test_a_third_concurrent_run_waits_until_one_of_two_ends(cli: FakeCLI):
    cli.will(stdout=_cli_reply(), hold=True)
    runner = _runner(cli, max_parallel_agents=2)
    results: list[AgentResult] = []
    threads = [
        threading.Thread(target=lambda: results.append(runner.run_agent(SPEC))) for _ in range(3)
    ]
    for thread in threads:
        thread.start()

    _wait_until(lambda: len(cli.started()) == 2)
    time.sleep(0.5)
    assert len(cli.started()) == 2
    cli.release(cli.started()[0])
    _wait_until(lambda: len(cli.started()) == 3)
    for pid in cli.started():
        cli.release(pid)
    for thread in threads:
        thread.join(timeout=10)

    assert len(results) == 3


def test_at_most_three_agents_run_at_once_by_default():
    assert MAX_PARALLEL_AGENTS == 3
    assert AgentRunner(FakeBackend([])).max_parallel_agents == 3


def test_the_fake_backend_returns_its_results_in_order_and_records_the_specs():
    first = AgentResult(output=OUTPUT, usage=Usage(model="haiku", duration_ms=1))
    second = AgentResult(output={"score": 1, "reasons": []}, usage=Usage(model="haiku"))
    backend = FakeBackend([first, second])
    other = SPEC.model_copy(update={"input": "Offer: Barista at Café Exemple"})
    runner = AgentRunner(backend)

    assert runner.run_agent(SPEC) == first
    assert runner.run_agent(other) == second
    assert backend.specs == [SPEC, other]
    with pytest.raises(LookupError):
        runner.run_agent(SPEC)


def _on_application(agent: str = "drafting") -> AgentSpec:
    return SPEC.model_copy(update={"name": agent})


def _result() -> AgentResult:
    return AgentResult(output=OUTPUT, usage=Usage(model="haiku"))


def _run_in_thread(
    runner: AgentRunner, spec: AgentSpec, application_id: int | None
) -> threading.Thread:
    thread = threading.Thread(
        target=lambda: runner.run_agent(spec, application_id=application_id), daemon=True
    )
    thread.start()
    return thread


def test_the_runner_says_which_agent_runs_on_which_application_while_it_runs():
    hold = threading.Event()
    backend = FakeBackend([_result(), _result()], hold)
    runner = AgentRunner(backend)
    assert runner.running() == {}

    first = _run_in_thread(runner, _on_application("filling"), 4)
    second = _run_in_thread(runner, _on_application("review"), 7)
    _wait_until(lambda: len(backend.specs) == 2)

    assert runner.running() == {4: "filling", 7: "review"}
    hold.set()
    first.join(10)
    second.join(10)
    assert runner.running() == {}


def test_a_run_on_no_application_is_not_listed():
    hold = threading.Event()
    backend = FakeBackend([_result()], hold)
    runner = AgentRunner(backend)

    thread = _run_in_thread(runner, SPEC, None)
    _wait_until(lambda: backend.started.is_set())

    assert runner.running() == {}
    hold.set()
    thread.join(10)


@pytest.mark.parametrize(
    "failure",
    [
        AgentError("drafting", FailureKind.UNKNOWN),
        RuntimeError("the backend broke"),
        AgentResult(output={"score": "high"}, usage=Usage(model="haiku")),  # refused by the schema
    ],
)
def test_a_failed_run_is_no_longer_running_and_the_agent_can_run_again(
    failure: AgentError | RuntimeError | AgentResult,
):
    backend = FakeBackend([failure, _result()])
    runner = AgentRunner(backend)

    with pytest.raises((AgentError, RuntimeError)):
        runner.run_agent(_on_application(), application_id=4)

    assert runner.running() == {}
    assert runner.run_agent(_on_application(), application_id=4).output == OUTPUT
    assert runner.running() == {}


def test_an_application_stays_running_until_its_last_run_ends():
    holds = [threading.Event(), threading.Event()]
    started: list[threading.Event] = []

    class OneAfterTheOther:
        def run(self, spec: AgentSpec) -> AgentResult:
            started.append(threading.Event())
            started[-1].set()
            holds[len(started) - 1].wait()
            return _result()

    runner = AgentRunner(OneAfterTheOther())
    first = _run_in_thread(runner, _on_application(), 4)
    _wait_until(lambda: len(started) == 1)
    second = _run_in_thread(runner, _on_application(), 4)  # the same agent, as no lock forbids it
    _wait_until(lambda: len(started) == 2)

    holds[0].set()
    first.join(10)
    assert runner.running() == {4: "drafting"}
    holds[1].set()
    second.join(10)
    assert runner.running() == {}


@pytest.mark.usefixtures("logged_in_claude")
def test_the_real_claude_cli_answers_a_tiny_schema():
    spec = AgentSpec(
        name="adder",
        model="haiku",
        effort="low",
        system_prompt="Add the two numbers you are given.",
        json_schema={
            "type": "object",
            "properties": {"sum": {"type": "integer"}},
            "required": ["sum"],
            "additionalProperties": False,
        },
        input="2 and 3",
    )

    result = AgentRunner(ClaudeCLI()).run_agent(spec)

    assert result.output == {"sum": 5}
    assert result.usage.output_tokens > 0
    assert result.usage.cost_usd > 0
