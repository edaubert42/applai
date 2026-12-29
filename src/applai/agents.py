"""Every agent runs through AgentRunner.run_agent(spec), and no agent gets a tool.

ADR 0002, 0003 and 0011: an AgentSpec has no field for tools or MCP servers and refuses any
field it does not know, and no backend gives an agent a tool (applai.backends.claude_cli passes
--tools "" and --strict-mcp-config with no --mcp-config). Giving agents tools from applAI's own
MCP server will be a change to this module, never something a spec can ask for.

Two exceptions, each a method of its own, traced as run_agent is. Under ADR 0011,
AgentRunner.run_in_chrome(spec, settings) runs an agent with Claude in Chrome's tools alone, held
to its one tab by the hook its settings file runs (applai.chrome.settings). Under ADR 0027,
AgentRunner.run_on_web(spec) runs one with WebSearch and WebFetch alone: the company_reader
(applai.texts.draft.company).

The same agent never runs twice at once on one offer or application: a run locks it with
AgentRunner.lock() and the lock is released when the run ends, however it ends. Locks
live in this process, the only one applAI runs.

AgentRunner.running() says, without locking anything, which agent runs now on which
application: the Applications dashboard reads it.

AgentRunner.ended() ends every run on an application and starts none meanwhile: the candidate
takes it over (applai.apply.copilot_take_over). A run it ended fails, whatever it answers late.
A stage that runs agents after code of its own declares itself with stage(), to be waited for.
"""

import threading
import time
from collections import deque
from collections.abc import Callable, Generator, Iterable
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Annotated, Any, Literal, Protocol, runtime_checkable

from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Engine

from applai.trace import OK, RUNNING, UNEXPECTED, Run, finish_run, record_run, utc_now

MAX_PARALLEL_AGENTS = 3


class FailureKind(StrEnum):
    CLI_MISSING = "cli_missing"
    # The CLI failed: what its api_error_status says, or unknown when it says nothing.
    RATE_LIMIT = "rate_limit"
    OVERLOADED = "overloaded"
    API_ERROR = "api_error"
    UNKNOWN = "unknown"
    TIMEOUT = "timeout"
    UNREADABLE_OUTPUT = "unreadable_output"
    SCHEMA_MISMATCH = "schema_mismatch"
    NO_RECORDING = "no_recording"
    NO_CHROME = "no_chrome"  # the backend runs no agent in Chrome
    STOPPED = "stopped"  # the candidate took the application over (AgentRunner.ended)


class AgentError(Exception):
    """A failed agent run. Its message holds only the agent's name and the failure."""

    def __init__(self, agent: str, kind: FailureKind, detail: str = "") -> None:
        self.agent = agent
        self.kind = kind
        super().__init__(f"agent {agent} failed: {kind}" + (f" ({detail})" if detail else ""))


class AlreadyRunning(Exception):
    """The agent already runs on this offer or application: this run does not start."""

    def __init__(self, agent: str, on: str) -> None:
        super().__init__(f"agent {agent} is already running on {on}")


class StillRunning(Exception):
    """A run told to end, or a stage that holds its lock, still goes on after the wait."""


class RunLock:
    """One agent marked running on one offer or application, until release().

    As a context manager it is released on leaving the block, whatever ends it. Releasing it
    again does nothing: it never frees a later lock of the same agent on the same subject.
    """

    def __init__(
        self, agent: str, on: str, locked: set[tuple[str, str]], guard: threading.Lock
    ) -> None:
        self.agent, self.on = agent, on
        self._locked, self._guard = locked, guard
        self._released = False

    def release(self) -> None:
        with self._guard:
            if not self._released:
                self._released = True
                self._locked.discard((self.agent, self.on))

    def __enter__(self) -> "RunLock":
        return self

    def __exit__(self, *_: object) -> None:
        self.release()


def locked_subject(*, offer_id: int | None = None, application_id: int | None = None) -> str:
    """What a lock is on: one offer or one application."""
    if (offer_id is None) == (application_id is None):
        raise ValueError("a lock is on an offer_id or an application_id, one of them")
    return f"offer {offer_id}" if application_id is None else f"application {application_id}"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


Effort = Literal["low", "medium", "high", "xhigh", "max"]


class AgentSpec(_Frozen):
    """One run of one agent. There is deliberately no way to give it a tool."""

    name: Annotated[str, Field(min_length=1)]
    # On the command line: a leading dash or a space must not read as another option.
    model: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._\[\]-]*$")]
    effort: Effort
    system_prompt: Annotated[str, Field(min_length=1)]
    json_schema: dict[str, Any]
    input: Annotated[str, Field(repr=False)]

    @field_validator("json_schema")
    @classmethod
    def _is_a_json_schema(cls, schema: dict[str, Any]) -> dict[str, Any]:
        Draft202012Validator.check_schema(schema)
        return schema


class Usage(_Frozen):
    model: str
    duration_ms: int = 0
    input_tokens: int = 0  # cached input included
    output_tokens: int = 0
    cost_usd: float = 0.0  # estimated at API list price


class AgentResult(_Frozen):
    output: dict[str, Any]  # the parsed JSON, matching the spec's schema
    usage: Usage
    run_id: int | None = None  # the agent_runs row run_agent recorded, if it recorded one


class Backend(Protocol):
    def run(self, spec: AgentSpec) -> AgentResult: ...


@runtime_checkable
class ChromeBackend(Protocol):
    def run_in_chrome(
        self, spec: AgentSpec, settings: Path, cwd: Path | None = None
    ) -> AgentResult: ...


@runtime_checkable
class WebBackend(Protocol):
    def run_on_web(self, spec: AgentSpec) -> AgentResult: ...


@runtime_checkable
class StoppableBackend(Protocol):
    def stop(self, spec: AgentSpec) -> None:
        """End the run of that very spec, if it goes on: asked again until it is over."""
        ...


@dataclass(eq=False)
class _Run:
    """One run on an application, from its call to run_agent on: ended says it was told to end."""

    spec: AgentSpec
    application_id: int
    ended: bool = False


class AgentRunner:
    """Runs agents on one backend, at most max_parallel_agents at once across threads."""

    def __init__(self, backend: Backend, max_parallel_agents: int = MAX_PARALLEL_AGENTS) -> None:
        if max_parallel_agents < 1:
            raise ValueError("max_parallel_agents must be at least 1")
        self.backend = backend
        self.max_parallel_agents = max_parallel_agents
        self._slots = threading.BoundedSemaphore(max_parallel_agents)
        self._locked: set[tuple[str, str]] = set()
        # How many runs of each agent are on each application right now (see running()).
        self._running: dict[tuple[str, int], int] = {}
        self._runs: list[_Run] = []  # those of applications, to end them
        self._ending: list[int] = []  # the applications ended() holds, once per block
        self._staged: list[int] = []  # the applications a stage() goes on for, once each
        self._guard = threading.Lock()

    def running(self) -> dict[int, str]:
        """The agent running now on each application that has one: an observation, no lock.

        Of two agents on one application, the one that started first."""
        with self._guard:
            running: dict[int, str] = {}
            for agent, application_id in self._running:
                running.setdefault(application_id, agent)
            return running

    @contextmanager
    def _observed(self, agent: str, application_id: int | None) -> Generator[None]:
        """Count the run on its application from here to the end of the block, however it ends."""
        if application_id is None:
            yield
            return
        key = (agent, application_id)
        with self._guard:
            self._running[key] = self._running.get(key, 0) + 1
        try:
            yield
        finally:
            with self._guard:
                self._running[key] -= 1
                if not self._running[key]:
                    del self._running[key]

    def lock(
        self, agent: str, *, offer_id: int | None = None, application_id: int | None = None
    ) -> RunLock:
        """Mark the agent running on the offer or the application, or raise AlreadyRunning: its
        runs are being ended too."""
        on = locked_subject(offer_id=offer_id, application_id=application_id)
        with self._guard:
            if (agent, on) in self._locked or application_id in self._ending:
                raise AlreadyRunning(agent, on)
            self._locked.add((agent, on))
        return RunLock(agent, on, self._locked, self._guard)

    def held(self, agent: str, on: str | None = None) -> int:
        """How many locks of the agent are held now, on any subject or on `on` (locked_subject)."""
        with self._guard:
            return sum(1 for name, at in self._locked if name == agent and on in (None, at))

    def stage(
        self, name: str, application_id: int, refused: Callable[[str], None]
    ) -> AbstractContextManager[None]:
        """Declare a stage on the application from this call to the end of its block: ended()
        waits for it. While ended() holds the application, none begins: refused is handed why,
        to keep it, and AgentError (STOPPED) is raised."""
        with self._guard:
            begins = application_id not in self._ending
            if begins:
                self._staged.append(application_id)
        if not begins:
            error = AgentError(name, FailureKind.STOPPED)
            refused(str(error))
            raise error
        return self._declared(application_id)

    @contextmanager
    def _declared(self, application_id: int) -> Generator[None]:
        try:
            yield
        finally:
            with self._guard:
                self._staged.remove(application_id)

    @contextmanager
    def ended(self, application_id: int, within_s: float) -> Generator[None]:
        """End every run on the application, then the block, once no run, lock nor stage() on it
        goes on; none starts until the block ends. Raises StillRunning after
        within_s: a run told to end still fails (STOPPED) when it is over."""
        with self._guard:
            self._ending.append(application_id)
        try:
            deadline = time.monotonic() + within_s
            while self._busy(application_id):
                if time.monotonic() >= deadline:
                    raise StillRunning(f"an agent still runs on application {application_id}")
                time.sleep(0.05)
            yield
        finally:
            with self._guard:
                self._ending.remove(application_id)

    def _busy(self, application_id: int) -> bool:
        """Tell the application's runs to end, and say whether a run or a lock on it is left."""
        on = locked_subject(application_id=application_id)
        with self._guard:
            runs = [run for run in self._runs if run.application_id == application_id]
            for run in runs:
                run.ended = True
            busy = any(at == application_id for _, at in self._running)
            busy = busy or any(at == on for _, at in self._locked)
            busy = busy or application_id in self._staged
        if isinstance(self.backend, StoppableBackend):
            for run in runs:
                self.backend.stop(run.spec)
        return busy

    def run_agent(
        self,
        spec: AgentSpec,
        *,
        database: Engine | None = None,
        offer_id: int | None = None,
        application_id: int | None = None,
    ) -> AgentResult:
        """Run the agent. Given the database and the offer it works on, record the run.

        The run is recorded as it starts, outcome running, then completed whether it
        succeeds or fails (see applai.trace), and the result holds the id of its row.
        Without them nothing is recorded.
        """
        return self._traced(spec, lambda: self.backend.run(spec), database, offer_id,
                            application_id)  # fmt: skip

    def run_in_chrome(
        self,
        spec: AgentSpec,
        settings: Path,
        *,
        cwd: Path | None = None,
        database: Engine | None = None,
        offer_id: int | None = None,
        application_id: int | None = None,
    ) -> AgentResult:
        """Run the agent with Claude in Chrome and the hook settings names (ADR 0011), recorded
        as run_agent records it. Given cwd, absolute, it works there and may read the files under
        it, none elsewhere; without, it may read no file. A backend that cannot raises an
        AgentError."""
        if cwd is not None and not cwd.is_absolute():
            raise ValueError("a working directory is given by its absolute path")

        def call() -> AgentResult:
            if not isinstance(self.backend, ChromeBackend):
                raise AgentError(spec.name, FailureKind.NO_CHROME)
            return self.backend.run_in_chrome(spec, settings, cwd)

        return self._traced(spec, call, database, offer_id, application_id)

    @property
    def reaches_web(self) -> bool:
        """Whether the backend runs an agent on the web: the demo's never does (ADR 0007)."""
        return isinstance(self.backend, WebBackend)

    def run_on_web(
        self,
        spec: AgentSpec,
        *,
        database: Engine,
        offer_id: int,
        application_id: int,
        succeeded: str = OK,
    ) -> AgentResult:
        """Run the agent with WebSearch and WebFetch alone (ADR 0027), recorded as run_agent
        records it, on a backend that reaches the web. succeeded is the outcome of a run that
        succeeds: RUNNING when the caller gives it its own once it has checked what it found."""
        backend = self.backend
        if not isinstance(backend, WebBackend):
            raise TypeError(f"the backend runs no agent on the web: {spec.name}")
        call = partial(backend.run_on_web, spec)
        return self._traced(spec, call, database, offer_id, application_id, succeeded)

    def _traced(
        self,
        spec: AgentSpec,
        call: Callable[[], AgentResult],
        database: Engine | None,
        offer_id: int | None,
        application_id: int | None,
        succeeded: str = OK,
    ) -> AgentResult:
        if (database is None) != (offer_id is None):
            raise ValueError("run_agent takes the database and offer_id together, or neither")
        if database is None or offer_id is None:
            return self._run(spec, application_id, call)
        started_at, clock = utc_now(), time.monotonic()
        run_id = record_run(
            database,
            offer_id=offer_id,
            application_id=application_id,
            run=Run(
                agent=spec.name,
                model=spec.model,
                effort=spec.effort,
                started_at=started_at,
                duration_ms=0,
                input_tokens=None,
                output_tokens=None,
                cost_usd=None,
                outcome=RUNNING,
            ),
        )
        try:
            result = self._run(spec, application_id, call)
        except Exception as error:
            outcome = error.kind.value if isinstance(error, AgentError) else UNEXPECTED
            finish_run(
                database,
                run_id,
                Run(
                    agent=spec.name,
                    model=spec.model,
                    effort=spec.effort,
                    started_at=started_at,
                    duration_ms=round((time.monotonic() - clock) * 1000),
                    input_tokens=None,
                    output_tokens=None,
                    cost_usd=None,
                    outcome=outcome,
                ),
            )
            raise
        usage = result.usage
        finish_run(
            database,
            run_id,
            Run(
                agent=spec.name,
                model=usage.model,
                effort=spec.effort,
                started_at=started_at,
                duration_ms=usage.duration_ms,
                input_tokens=usage.input_tokens,
                output_tokens=usage.output_tokens,
                cost_usd=usage.cost_usd,
                outcome=succeeded,
            ),
        )
        return result.model_copy(update={"run_id": run_id})

    def _run(
        self, spec: AgentSpec, application_id: int | None, call: Callable[[], AgentResult]
    ) -> AgentResult:
        if application_id is None:
            with self._slots:
                result = call()
        else:
            result = self._endable(_Run(spec, application_id), call)
        # Checked here, not in each backend, so no backend can return what the schema refuses.
        validator = Draft202012Validator(spec.json_schema)
        # The stubs keep an untyped, deprecated overload of is_valid.
        if not validator.is_valid(result.output):  # pyright: ignore[reportUnknownMemberType]
            raise AgentError(spec.name, FailureKind.SCHEMA_MISMATCH)
        return result

    def _endable(self, run: _Run, call: Callable[[], AgentResult]) -> AgentResult:
        """The call's result, once a slot is free, or STOPPED when ended() told the run to end
        before it was over: what it answered then is dropped."""
        stopped = AgentError(run.spec.name, FailureKind.STOPPED)
        with self._observed(run.spec.name, run.application_id):
            with self._guard:
                run.ended = run.application_id in self._ending
                self._runs.append(run)
            try:
                while not self._slots.acquire(timeout=0.1):
                    if run.ended:
                        raise stopped
                try:
                    if run.ended:
                        raise stopped
                    result = call()
                finally:
                    self._slots.release()
            except Exception:
                if run.ended:
                    raise stopped from None
                raise
            finally:
                with self._guard:
                    self._runs.remove(run)  # past this, ended() no longer tells it to end
        if run.ended:
            raise stopped
        return result


class FakeBackend:
    """Returns its scripted results in order, raising those that are exceptions, and records
    the specs it received.

    Given hold, each run sets started, then waits until hold is set to return.
    """

    def __init__(
        self, results: Iterable[AgentResult | Exception], hold: threading.Event | None = None
    ) -> None:
        self._results = deque(results)
        self._lock = threading.Lock()
        self._hold = hold
        self.started = threading.Event()
        self.specs: list[AgentSpec] = []
        self.settings: list[Path] = []  # those of the runs in Chrome
        self.cwd: list[Path | None] = []  # likewise, the working directory of each

    def run_in_chrome(
        self, spec: AgentSpec, settings: Path, cwd: Path | None = None
    ) -> AgentResult:
        self.settings.append(settings)
        self.cwd.append(cwd)
        return self.run(spec)

    def run(self, spec: AgentSpec) -> AgentResult:
        with self._lock:
            self.specs.append(spec)
            result = self._results.popleft() if self._results else None
        self.started.set()
        if self._hold is not None:
            self._hold.wait()
        if result is None:
            raise LookupError(f"FakeBackend has no result left for agent {spec.name}")
        if isinstance(result, Exception):
            raise result
        return result
