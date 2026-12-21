"""The CV tailoring a copilot starts early, its models and the runs it leaves."""

import threading
from collections import deque
from pathlib import Path

import pytest
from chrome_reading import chrome_app
from code_filling import NOON
from cv_tailoring import BULLETS, cv_change, tailored_cv
from demo_cv import demo_cv_sources
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentSpec, FailureKind, Usage
from applai.models import AgentRun, CvChange, DraftAnswer

TAILORING, DRAFTING, JUDGE = "cv_tailoring", "drafting", "drafting_judge"


HEADLINE = "Analytics engineer"  # the tailored title line, tailored_cv's


TAILORED = tailored_cv(cv_change("reorder", BULLETS, order=[2, 0, 1]))


FAILED = AgentError(TAILORING, FailureKind.TIMEOUT)


WHY = [{"text": "Je prévois les délais de livraison de 120 entrepôts.", "facts": ["F3"]}]


ANSWERED = AgentResult(output={"answers": {"5": WHY}}, usage=Usage(model="claude-opus-5-5"))


VERDICTS = {"verdicts": [{"supported": True, "reason": None}]}


JUDGED = AgentResult(output=VERDICTS, usage=Usage(model="claude-haiku-5-5"))


class Models:
    """The models, each agent answering its own results in order; a held agent's runs wait until
    it is freed."""

    def __init__(self, *held: str, tailoring: list[AgentResult | Exception] | None = None) -> None:
        self.results: dict[str, deque[AgentResult | Exception]] = {
            TAILORING: deque(tailoring or [TAILORED]),
            DRAFTING: deque([ANSWERED]),
            JUDGE: deque([JUDGED]),
        }
        self.reached = {name: threading.Event() for name in held}
        self.free = {name: threading.Event() for name in held}
        self.names: list[str] = []
        self._lock = threading.Lock()

    def run(self, spec: AgentSpec) -> AgentResult:
        with self._lock:
            self.names.append(spec.name)
            left = self.results.get(spec.name)
            result = left.popleft() if left else LookupError(f"no result for {spec.name}")
        if spec.name in self.free:
            self.reached[spec.name].set()
            self.free[spec.name].wait(30)
        if isinstance(result, Exception):
            raise result
        return result


@pytest.fixture
def engine(scanned_engine: Engine, tmp_path: Path) -> Engine:
    """The demo profile with its French CV source: CV tailoring runs."""
    write_profile_without_cv_sources(tmp_path)
    demo_cv_sources(tmp_path, "fr")
    return scanned_engine


def chrome_client(tmp_path: Path, backend: Models) -> TestClient:
    return TestClient(
        chrome_app(tmp_path, backend, clock=lambda: NOON), base_url="http://127.0.0.1"
    )


def agent_runs(engine: Engine, aid: int) -> dict[str, AgentRun]:
    with Session(engine) as session:
        query = select(AgentRun).where(AgentRun.application_id == aid).order_by(AgentRun.id)
        return {run.agent: run for run in session.scalars(query)}


def statuses(engine: Engine, model: type[CvChange] | type[DraftAnswer], aid: int) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(select(model.status).where(model.application_id == aid)))
