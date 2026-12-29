"""The ClaudeCLI backend runs an agent with `claude -p` on the candidate's subscription (ADR 0002).

Every run passes --tools "" and --strict-mcp-config with no --mcp-config (ADR 0003): the agent
gets no tool. Two exceptions. Under ADR 0027, run_on_web gives WebSearch and WebFetch alone, for
WEB_TIMEOUT_S at most. Under ADR 0011, run_in_chrome adds Claude in Chrome's tools
alone (`--chrome --allowedTools "mcp__claude-in-chrome__*"`, --tools "" kept), held to its one
tab by the hook its settings file runs (applai.chrome.settings). It may wait CHROME_TIMEOUT_S:
each call can wait for the send lock. Claude in Chrome's file upload sends only files the session
may read, and with --tools "" it may read none: given a working directory, the run gets the
built-in Read tool alone (--tools "Read", never in --allowedTools) and works there, so it may
read the files under it, those it attaches, and no other.

A run told to end (stop) gets a SIGTERM, for the CLI to end what it started, then, still there
KILL_AFTER_S later, a SIGKILL.

An agent's input may hold the candidate's data. It reaches the CLI on stdin, not on the
command line, and an AgentError names the agent and the kind of failure, never the input
nor what the CLI printed, which may quote it.
"""

import json
import os
import subprocess
import time
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, Usage

CLI_TIMEOUT_S = 600.0
CHROME_TIMEOUT_S = 900.0  # applai.chrome.hook: each call in the tab may wait 30 s for its lock
KILL_AFTER_S = 3.0
CHROME_TOOLS = "mcp__claude-in-chrome__*"
WEB_TIMEOUT_S = 180.0  # the first cover letter waits for it; a run took 47 s
WEB_TOOLS = "WebSearch,WebFetch"
# Started with either, `claude -p --chrome` gets no Claude in Chrome tool: a run in Chrome
# drops them, so the CLI uses the sign-in it keeps (`claude /login`); nothing else changes.
CHROME_DROPPED_ENV = ("CLAUDE_CODE_OAUTH_TOKEN", "ANTHROPIC_BASE_URL")


class _CLITokens(BaseModel):
    input_tokens: int
    output_tokens: int
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0


class _CLIModelUsage(BaseModel):
    output_tokens: int = Field(0, alias="outputTokens")


class _CLIStatus(BaseModel):
    """How a run ended, in a reply that may hold nothing else when it failed."""

    is_error: bool = False
    api_error_status: int | None = None


class _CLIReply(BaseModel):
    """The part of `claude -p --output-format json` applAI reads."""

    is_error: bool
    duration_ms: int
    total_cost_usd: float
    usage: _CLITokens
    model_usage: dict[str, _CLIModelUsage] = Field({}, alias="modelUsage")
    structured_output: dict[str, Any] | None = None


@dataclass(eq=False)
class _Call:
    spec: AgentSpec
    process: subprocess.Popen[str]
    told_at: float | None = None  # when it was told to end


class ClaudeCLI:
    """Runs an agent with `claude -p` on the candidate's Claude subscription (ADR 0002)."""

    def __init__(
        self,
        executable: str = "claude",
        timeout_s: float = CLI_TIMEOUT_S,
        chrome_timeout_s: float = CHROME_TIMEOUT_S,
        web_timeout_s: float = WEB_TIMEOUT_S,
    ) -> None:
        self.executable = executable
        self.timeout_s, self.chrome_timeout_s = timeout_s, chrome_timeout_s
        self.web_timeout_s = web_timeout_s
        self._calls: list[_Call] = []  # those going on

    def command(
        self, spec: AgentSpec, tools: Literal["", "Read", "WebSearch,WebFetch"] = ""
    ) -> list[str]:
        return [
            self.executable,
            "-p",
            "--output-format",
            "json",
            "--tools",
            tools,
            "--system-prompt",
            spec.system_prompt,
            "--json-schema",
            json.dumps(spec.json_schema),
            "--model",
            spec.model,
            "--effort",
            spec.effort,
            "--strict-mcp-config",
        ]

    def run(self, spec: AgentSpec) -> AgentResult:
        return self._call(spec, self.command(spec), self.timeout_s)

    def run_in_chrome(
        self, spec: AgentSpec, settings: Path, cwd: Path | None = None
    ) -> AgentResult:
        """Claude in Chrome's tools alone and the hook of settings; given cwd, the built-in Read
        tool too, never allowed without asking, and the run works there: its file upload may
        read the files under cwd."""
        command = self.command(spec, "" if cwd is None else "Read")
        chrome = ["--chrome", "--settings", str(settings), "--allowedTools", CHROME_TOOLS]
        env = {name: v for name, v in os.environ.items() if name not in CHROME_DROPPED_ENV}
        return self._call(spec, [*command, *chrome], self.chrome_timeout_s, env, cwd)

    def run_on_web(self, spec: AgentSpec) -> AgentResult:
        """The built-in WebSearch and WebFetch alone, allowed without asking (ADR 0027)."""
        command = [*self.command(spec, WEB_TOOLS), "--allowedTools", WEB_TOOLS]
        return self._call(spec, command, self.web_timeout_s)

    def stop(self, spec: AgentSpec) -> None:
        """End the run of that very spec, if it goes on: asked again until it is over."""
        for call in [call for call in self._calls if call.spec is spec]:
            if call.told_at is None:
                call.told_at = time.monotonic()
                call.process.terminate()
            elif time.monotonic() - call.told_at >= KILL_AFTER_S:
                call.process.kill()

    def _call(
        self,
        spec: AgentSpec,
        command: list[str],
        timeout_s: float,
        env: dict[str, str] | None = None,  # None: the whole environment
        cwd: Path | None = None,  # None: applAI's
    ) -> AgentResult:
        stdout, code = "", 0
        done: FailureKind | None = None
        try:
            with subprocess.Popen(
                command,
                env=env,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
            ) as process:
                self._calls.append(going := _Call(spec, process))
                try:
                    stdout, _ = process.communicate(spec.input, timeout=timeout_s)
                except BaseException:  # as subprocess.run: no run outlives its call
                    process.kill()
                    raise
                finally:
                    self._calls.remove(going)
                code = process.returncode
        except FileNotFoundError:
            done = FailureKind.CLI_MISSING
        except subprocess.TimeoutExpired:
            done = FailureKind.TIMEOUT
        # Raised outside the except blocks, so the error chains to nothing that holds what
        # the CLI printed.
        if done is not None:
            detail = f"after {timeout_s:g} s" if done is FailureKind.TIMEOUT else ""
            raise AgentError(spec.name, done, detail)
        if code != 0:
            raise AgentError(spec.name, _error_kind(stdout), f"code {code}")
        return _read(spec, stdout)


def _error_kind(stdout: str) -> FailureKind:
    """What a failed CLI run says its error is: the status of the API's answer, never its text."""
    status: _CLIStatus | None = None
    with suppress(ValidationError):
        status = _CLIStatus.model_validate_json(stdout)
    code = status.api_error_status if status else None
    if code == 429:
        return FailureKind.RATE_LIMIT
    if code == 529:
        return FailureKind.OVERLOADED
    return FailureKind.UNKNOWN if code is None else FailureKind.API_ERROR


def _read(spec: AgentSpec, stdout: str) -> AgentResult:
    with suppress(ValidationError):
        if _CLIStatus.model_validate_json(stdout).is_error:
            raise AgentError(spec.name, _error_kind(stdout), "the CLI reported an error")
    reply: _CLIReply | None = None
    with suppress(ValidationError):
        reply = _CLIReply.model_validate_json(stdout)
    if reply is None:
        raise AgentError(spec.name, FailureKind.UNREADABLE_OUTPUT)
    if reply.structured_output is None:
        raise AgentError(spec.name, FailureKind.UNREADABLE_OUTPUT, "no structured output")
    models = reply.model_usage
    tokens = reply.usage
    return AgentResult(
        output=reply.structured_output,
        usage=Usage(
            # The CLI names the model it used, the spec may only give an alias.
            model=max(models, key=lambda m: models[m].output_tokens) if models else spec.model,
            duration_ms=reply.duration_ms,
            input_tokens=tokens.input_tokens
            + tokens.cache_creation_input_tokens
            + tokens.cache_read_input_tokens,
            output_tokens=tokens.output_tokens,
            cost_usd=reply.total_cost_usd,
        ),
    )
