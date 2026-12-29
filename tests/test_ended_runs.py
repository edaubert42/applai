"""AgentRunner.ended() ends the runs on one application (#1455): the CLI's process, a run that waits
for a slot, what holds a lock; none starts meanwhile, and a late answer is dropped."""

import os
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import wait_until
from fake_cli import OUTPUT, FakeCLI, cli_reply

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    AlreadyRunning,
    FakeBackend,
    StillRunning,
    Usage,
)
from applai.backends.claude_cli import ClaudeCLI

SPEC = AgentSpec(
    name="triage",
    model="haiku",
    effort="low",
    system_prompt="Score the offer.",
    json_schema={"type": "object"},
    input="Data engineer at Brindille Logistique, Lyon.",
)
ANSWER = AgentResult(output=OUTPUT, usage=Usage(model="haiku"))


def _alive(pid: str) -> bool:
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    return True


def _failure(run: Future[AgentResult]) -> str:
    error = run.exception(10)
    assert isinstance(error, AgentError)
    return error.kind.value


@pytest.mark.parametrize("stubborn", [False, True])
def test_the_cli_s_process_is_over_when_the_block_starts_and_others_go_on(
    tmp_path: Path, stubborn: bool
):
    cli = FakeCLI(tmp_path)
    cli.will(stdout=cli_reply(), hold=True, stubborn=stubborn)
    runner = AgentRunner(ClaudeCLI(str(cli.executable), 30))
    with ThreadPoolExecutor(2) as pool:
        mine = pool.submit(runner.run_agent, SPEC, application_id=1)
        wait_until(lambda: len(cli.started()) == 1)
        [pid] = cli.started()
        other = pool.submit(runner.run_agent, SPEC.model_copy(), application_id=2)
        wait_until(lambda: len(cli.started()) == 2)
        with runner.ended(1, 10):
            assert not _alive(pid)
            assert runner.running() == {2: "triage"}
        assert _failure(mine) == "stopped"
        cli.release(next(p for p in cli.started() if p != pid))
        assert other.result(10).output == OUTPUT


def test_a_run_that_waits_for_a_slot_ends_and_none_starts_nor_locks_until_the_block_ends():
    hold = threading.Event()
    backend = FakeBackend([ANSWER, ANSWER], hold)
    runner = AgentRunner(backend, max_parallel_agents=1)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(runner.run_agent, SPEC, application_id=2)
        assert backend.started.wait(10)
        queued = pool.submit(runner.run_agent, SPEC, application_id=1)
        wait_until(lambda: 1 in runner.running())
        with runner.ended(1, 5):
            assert _failure(queued) == "stopped"
            with pytest.raises(AgentError):
                runner.run_agent(SPEC, application_id=1)
            with pytest.raises(AlreadyRunning):
                runner.lock("drafting", application_id=1)
            runner.lock("drafting", application_id=2).release()
        hold.set()
        assert first.result(10) == ANSWER
    assert runner.run_agent(SPEC, application_id=1) == ANSWER
    assert len(backend.specs) == 2


def test_a_run_that_does_not_end_in_time_raises_and_its_late_answer_is_dropped():
    hold = threading.Event()
    backend = FakeBackend([ANSWER, ANSWER], hold)  # it cannot be told to end
    runner = AgentRunner(backend)
    inside: list[Any] = []
    with ThreadPoolExecutor(1) as pool:
        late = pool.submit(runner.run_agent, SPEC, application_id=1)
        assert backend.started.wait(10)
        began = time.monotonic()
        with pytest.raises(StillRunning), runner.ended(1, 0.3):
            inside.append("free")
        assert (inside, time.monotonic() - began < 5) == ([], True)
        hold.set()
        assert _failure(late) == "stopped"
    with runner.ended(1, 0.3):
        inside.append("free")
    assert inside == ["free"]
    assert runner.run_agent(SPEC, application_id=1) == ANSWER
