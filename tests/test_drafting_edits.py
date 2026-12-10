"""Drafting learns from the candidate's edits: the most recent ones go with every draft."""

import json
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer
from applai.profile import load_profile
from applai.texts.drafting import DRAFTING_MODEL, SYSTEM_PROMPT, draft_application
from applai.texts.drafting_judge import JUDGE_MODEL
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
METIER = "Votre métier"
SENTENCE = "J'ai travaillé trois ans comme ingénieure données chez Northwind"
TITLE = "Data Engineer"


def _field(label: str) -> dict[str, Any]:
    return {"label": label, "type": "textarea", "required": True, "options": []}


def _drafting(labels: list[str], text: str = SENTENCE) -> list[AgentResult]:
    """Opus answers each question with text, citing F1; the judge finds it supported."""
    one = [{"text": text, "facts": ["F1"]}]
    drafted = {"answers": {str(i): one for i in range(len(labels))}}
    verdicts = {"verdicts": [{"supported": True, "reason": None}] * len(labels)}
    return [AgentResult(output=drafted, usage=Usage(model=DRAFTING_MODEL)),
            AgentResult(output=verdicts, usage=Usage(model=JUDGE_MODEL))]  # fmt: skip


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


@contextmanager
def _client(data_dir: Path, backend: FakeBackend | None = None) -> Generator[TestClient]:
    watch = (
        Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
        if backend is not None
        else None
    )
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _drafted(engine: Engine, labels: list[str]) -> tuple[int, list[int], FakeBackend]:
    """A fictional application with these questions, drafted: its id, its answers', the spec."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/{uuid4()}", title="Data engineer",
                      company="Pivoine Analytics", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="form_captured",
                                  form_fields=[_field(label) for label in labels])  # fmt: skip
        session.add(application)
        session.flush()
        application_id = application.id
    backend = FakeBackend(_drafting(labels))
    rows = draft_application(AgentRunner(backend), engine, application_id, load_profile(DEMO_DIR))
    return application_id, [row.id for row in rows], backend


def _sent_edits(engine: Engine) -> list[dict[str, str]] | None:
    """The edits the Drafting input of a next application carries, if any."""
    *_, backend = _drafted(engine, ["Poste actuel"])
    spec = next(spec for spec in backend.specs if spec.name == "drafting")
    return json.loads(spec.input).get("edits")


def _decide(client: TestClient, application_id: int, answer_id: int, **body: str) -> int:
    url = f"/api/applications/{application_id}/draft/{answer_id}"
    return client.post(url, json=body).status_code


def test_an_edit_on_one_application_reaches_the_drafting_input_of_the_next(
    data_dir: Path, engine: Engine
):
    application_id, [metier], _ = _drafted(engine, [METIER])
    with _client(data_dir) as client:
        assert _decide(client, application_id, metier, decision="edit", text=TITLE) == 200

    assert _sent_edits(engine) == [{"label": METIER, "before": SENTENCE, "after": TITLE}]


def test_only_the_last_20_edits_go_newest_first_and_an_answer_accepted_as_drafted_does_not(
    data_dir: Path, engine: Engine
):
    labels = [f"Question {n}" for n in range(22)]
    application_id, answers, _ = _drafted(engine, labels)
    with _client(data_dir) as client:
        for n, answer_id in enumerate(answers[:21]):
            assert _decide(client, application_id, answer_id, decision="edit", text=f"T{n}") == 200
        assert _decide(client, application_id, answers[21], decision="accept") == 200

    edits = _sent_edits(engine) or []

    assert [edit["label"] for edit in edits] == [f"Question {n}" for n in range(20, 0, -1)]
    assert edits[0] == {"label": "Question 20", "before": SENTENCE, "after": "T20"}


def test_an_edit_of_a_dropped_application_is_used_and_one_of_a_rejected_answer_is_not(
    data_dir: Path, engine: Engine
):
    dropped, [kept], _ = _drafted(engine, [METIER])
    rejected, [turned_down], _ = _drafted(engine, ["Pourquoi nous ?"])
    failed = AgentError("drafting", FailureKind.UNKNOWN, "code 1")
    backend = FakeBackend([failed])
    with _client(data_dir, backend) as client:
        assert _decide(client, dropped, kept, decision="edit", text=TITLE) == 200
        drop = client.post(f"/api/applications/{dropped}/drop", json={"reasons": ["salary"]})
        assert drop.status_code == 204
        assert _decide(client, rejected, turned_down, decision="edit", text="La mission.") == 200
        assert _decide(client, rejected, turned_down, decision="reject", reason="Vague") == 502

    edit = {"label": METIER, "before": SENTENCE, "after": TITLE}
    redraft = json.loads(backend.specs[0].input)  # the rejected answer, drafted again
    assert redraft["edits"] == [edit]
    assert _sent_edits(engine) == [edit]


def test_the_drafting_prompt_says_what_edits_are_and_that_writing_rules_win():
    prompt = " ".join(SYSTEM_PROMPT.split())
    assert "edits, when given: the candidate's most recent edits of earlier drafts" in prompt
    assert "An edit is an example, not a fact" in prompt
    assert "When an edit and a writing rule disagree, follow the writing rule." in prompt
