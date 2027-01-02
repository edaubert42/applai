"""The side panel's routes of a text's change (rewrite, variants, a pick, a new answer) refuse with
a code it words, the technical sentence of a refusal with no code of its own in applAI's log
(#1592). In the real app on a real database, on a filled copilot application; the models are
mocked."""

import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
from answer_rewriting import redrafted
from cv_tailoring import data_dir as data_dir  # fixture
from helpers import client_with
from pivoine_filling import ANSWER, IDENTITY, QUESTION, answered_application, form_field
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.apply.code_refill import PageRefill
from applai.models import Application, DraftAnswer, Label, WritingRule
from applai.orchestrator import Actor, ApplicationState, move
from applai.texts.draft.agent import AGENT as DRAFTING

AGAIN = "Je veux prévoir les délais de livraison des prêts entre bibliothèques."
OTHER = form_field("Une réussite en équipe ?", "textarea")
VERSION = {"text": AGAIN, "sentences": [{"text": AGAIN, "facts": ["F3"]}], "judge_issues": None}
OPUS = Usage(model="claude-opus-5-5")
REMARK = {"answer_id": 1, "passage": ANSWER, "text": "plus court", "keep": False}
ROUTES: dict[str, Any] = {  # what the panel posts, and its body
    "rewrite": {"remarks": [REMARK]},
    "questions": {"field": 6, "label": "Pourquoi les bibliothèques ?"},
    "answers/1/variants": {},
    "answers/1/variants/0": {},
}


def _no_fact(field: int) -> AgentResult:
    return AgentResult(
        output={"answers": {str(field): {"missing": "No fact says it."}}}, usage=OPUS
    )


def _varied() -> AgentResult:
    return AgentResult(output={"variants": [VERSION["sentences"]] * 3}, usage=OPUS)


NOT_JUDGED = LookupError("the judge finds no result")


class Meanwhile(FakeBackend):
    """The models, and what another writer does while a Drafting run goes."""

    then: Callable[[], None] = staticmethod(lambda: None)

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting":
            self.then()
        return super().run(spec)


@pytest.fixture
def engine(data_dir: Path, scanned_engine: Engine) -> Engine:
    """The CV tailoring tests' data directory, with today's scan done: no other run writes."""
    return scanned_engine


def _filled(engine: Engine, state: str = "filled", **values: Any) -> int:
    """A copilot application read and filled by code, its one answer with a variant to pick."""
    more: dict[str, Any] = {
        "copilot_at": datetime(2026, 11, 20, 9),
        "copilot_tab_id": 7,
        "copilot_language": "fr",
        "code_fill_reports": {},
        "fill_plan": [],
        "review_problems": [],
    }
    aid = answered_application(engine, [*IDENTITY, QUESTION], state, **(more | values))
    with Session(engine) as session, session.begin():
        answer = session.scalars(select(DraftAnswer)).one()
        answer.sentences = [{"text": ANSWER, "facts": ["F3"]}]
        stored = {"run_id": answer.agent_run_id, "instruction": None, "versions": [VERSION]}
        session.get_one(Application, aid).answer_variants = {str(answer.id): stored}
    return aid


def _dump(data_dir: Path) -> list[str]:
    with closing(sqlite3.connect(data_dir / "applai.db")) as database:
        return list(database.iterdump())


def _texts(engine: Engine) -> list[Any]:
    """What a refused change must not write: the texts, their labels and the writing rules."""
    with Session(engine) as session:
        answers = [(a.text, a.status) for a in session.scalars(select(DraftAnswer))]
        return [answers, session.query(Label).count(), session.query(WritingRule).count()]


def _draft_error(engine: Engine, aid: int) -> str | None:
    with Session(engine) as session:
        return session.get_one(Application, aid).draft_error


def _post(client: Any, aid: int, path: str, body: dict[str, Any] | None = None) -> tuple[int, Any]:
    sent = ROUTES[path] if body is None else body
    answered = client.post(f"/api/applications/{aid}/{path}", json=sent)
    return answered.status_code, answered.json()["detail"]


@pytest.mark.parametrize("path", ROUTES)
def test_a_click_while_drafting_runs_is_refused_with_its_code(
    engine: Engine, data_dir: Path, path: str
):
    aid = _filled(engine)
    before = _dump(data_dir)

    with client_with(data_dir, FakeBackend([])) as client:
        runner = cast(AgentRunner, cast(Any, client.app).state.watch.runner)
        with runner.lock(DRAFTING, application_id=aid):
            answers = [_post(client, aid, path) for _ in range(2)]

    assert answers == [(409, "refused_drafting")] * 2
    assert _dump(data_dir) == before


@pytest.mark.parametrize("state", ["sent", "dropped"])
@pytest.mark.parametrize("path", ROUTES)
def test_an_application_no_longer_open_is_refused_with_its_code(
    engine: Engine, data_dir: Path, path: str, state: str
):
    aid = _filled(engine, state)
    before = _dump(data_dir)

    with client_with(data_dir, FakeBackend([])) as client:
        answers = [_post(client, aid, path) for _ in range(2)]

    assert answers == [(409, "refused_texts_closed")] * 2
    assert _dump(data_dir) == before


@pytest.mark.parametrize(
    ("path", "status", "results"),
    [
        ("questions", 409, []),
        ("answers/1/variants/0", 409, []),
        ("rewrite", 502, [*redrafted(6, AGAIN)] * 2),
    ],
)
def test_a_change_while_the_fill_is_planned_is_refused_with_its_code(
    engine: Engine, data_dir: Path, path: str, status: int, results: list[Any]
):
    aid = _filled(engine, "answers_checked", fill_plan=None)
    before = _texts(engine)

    with client_with(data_dir, FakeBackend(results)) as client:
        answers = [_post(client, aid, path) for _ in range(2)]

    assert answers == [(status, "refused_planning")] * 2
    assert _texts(engine) == before


@pytest.mark.parametrize(
    ("path", "body", "state", "status"),
    [
        ("questions", {"field": 99, "label": "Pourquoi ?"}, {}, 422),
        ("questions", None, {"code_fill_reports": None}, 409),
        # the page code fills has another field where the answer's was
        ("answers/1/variants/0", None, {"fill_fields": [*IDENTITY, OTHER]}, 409),
    ],
    ids=["no-such-box", "not-read-by-code", "not-in-the-page"],
)
def test_a_box_applai_did_not_read_is_refused_with_its_code(
    engine: Engine,
    data_dir: Path,
    path: str,
    body: dict[str, Any] | None,
    state: dict[str, Any],
    status: int,
):
    aid = _filled(engine, **state)
    before = _dump(data_dir)

    with client_with(data_dir, FakeBackend([])) as client:
        answers = [_post(client, aid, path, body) for _ in range(2)]

    assert answers == [(status, "refused_unread_box")] * 2
    assert _dump(data_dir) == before


@pytest.mark.parametrize(
    ("path", "only_passage", "kept"),
    [
        ("questions", False, "no fact to answer field 6"),
        ("rewrite", False, "no text a field takes"),  # whole: the missing answer has none
        ("rewrite", True, "no fact to write"),
    ],
)
def test_a_question_no_fact_answers_is_refused_with_its_code(
    engine: Engine, data_dir: Path, path: str, only_passage: bool, kept: str
):
    aid = _filled(engine)
    before = _texts(engine)
    body = None if path == "questions" else {"remarks": [REMARK | {"only_passage": only_passage}]}

    with client_with(data_dir, FakeBackend([_no_fact(6), _no_fact(6)])) as client:
        answers = [_post(client, aid, path, body) for _ in range(2)]

    assert answers == [(502, "refused_no_fact")] * 2
    assert _texts(engine) == before
    assert kept in (_draft_error(engine, aid) or "")


@pytest.mark.parametrize("only_passage", [False, True], ids=["whole", "passage"])
def test_a_text_changed_while_it_was_drafted_again_is_refused_with_its_code(
    engine: Engine, data_dir: Path, only_passage: bool
):
    aid, edits = _filled(engine), list[str]()
    backend = Meanwhile([*redrafted(6, AGAIN)[:1], NOT_JUDGED] * 2)

    def edit() -> None:
        edits.append(ANSWER + " Encore." * (len(edits) + 1))  # the passage is still in it
        with Session(engine) as session, session.begin():
            session.scalars(select(DraftAnswer)).one().edited_text = edits[-1]

    backend.then = edit
    body = {"remarks": [REMARK | {"only_passage": only_passage}]}

    with client_with(data_dir, backend) as client:
        answers = [_post(client, aid, "rewrite", body) for _ in range(2)]

    assert answers == [(502, "refused_changed")] * 2
    with Session(engine) as session:
        assert session.scalars(select(DraftAnswer)).one().edited_text == edits[-1]
        assert session.query(Label).count() == 0


def test_a_passage_edited_away_since_the_panel_read_it_is_refused_as_changed(
    engine: Engine, data_dir: Path
):
    aid = _filled(engine)
    with Session(engine) as session, session.begin():
        session.scalars(select(DraftAnswer)).one().edited_text = AGAIN
    before = _dump(data_dir)

    with client_with(data_dir, FakeBackend([])) as client:
        answers = [_post(client, aid, "rewrite") for _ in range(2)]

    assert answers == [(422, "refused_changed")] * 2
    assert _dump(data_dir) == before


def test_a_text_changed_while_its_variant_was_picked_is_refused_with_its_code(
    engine: Engine, data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    aid, edits = _filled(engine), list[str]()

    def edit(*_: Any) -> None:  # another writer, between the pick's read and its write
        edits.append(f"{ANSWER} {len(edits)}")
        with Session(engine) as session, session.begin():
            session.scalars(select(DraftAnswer)).one().edited_text = edits[-1]

    monkeypatch.setattr(PageRefill, "ready", edit)
    with client_with(data_dir, FakeBackend([])) as client:
        answers = [_post(client, aid, "answers/1/variants/0") for _ in range(2)]

    assert answers == [(409, "refused_changed")] * 2
    with Session(engine) as session:
        assert session.scalars(select(DraftAnswer)).one().edited_text == edits[-1]
        assert session.query(Label).count() == 0


@pytest.mark.parametrize(
    ("path", "results"),
    [
        ("rewrite", redrafted(6, AGAIN)),
        ("questions", redrafted(6, AGAIN)),
        ("answers/1/variants", [_varied(), NOT_JUDGED]),
    ],
)
def test_an_application_sent_while_it_was_drafted_is_refused_as_closed(
    engine: Engine, data_dir: Path, path: str, results: list[Any]
):
    aid = _filled(engine)
    backend = Meanwhile(results)
    before = _texts(engine)

    def send() -> None:
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, aid)
            if application.state != ApplicationState.SENT:
                move(session, application, ApplicationState.SENT, Actor.CANDIDATE)

    backend.then = send
    with client_with(data_dir, backend) as client:
        answers = [_post(client, aid, path) for _ in range(2)]

    assert answers == [(502, "refused_texts_closed"), (409, "refused_texts_closed")]
    assert _texts(engine) == before


def test_a_variant_no_longer_there_is_refused_with_its_code(engine: Engine, data_dir: Path):
    aid = _filled(engine)
    before = _dump(data_dir)

    with client_with(data_dir, FakeBackend([])) as client:
        answers = [_post(client, aid, "answers/1/variants/3", {}) for _ in range(2)]

    assert answers == [(409, "refused_no_variant")] * 2
    assert _dump(data_dir) == before


@pytest.mark.parametrize(
    ("second", "code"),
    [
        (_no_fact(7), "refused_no_fact"),
        (AgentError("drafting", FailureKind.OVERLOADED), "refused_retry"),
    ],
    ids=["one-reason", "two-reasons"],
)
def test_a_rewrite_of_two_texts_says_a_reason_only_when_both_have_it(
    engine: Engine, data_dir: Path, second: AgentResult | Exception, code: str
):
    aid = _filled(engine)
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, aid)
        application.form_fields = [*IDENTITY, QUESTION, OTHER]
        first = session.scalars(select(DraftAnswer)).one()
        session.add(
            DraftAnswer(
                user_id=1,
                application_id=aid,
                agent_run_id=first.agent_run_id,
                kind="question",
                field_index=7,
                label=OTHER["label"],
                sentences=[],
                text=AGAIN,
                status="accepted",
            )
        )

    with client_with(data_dir, FakeBackend([_no_fact(6), second])) as client:
        answered = _post(client, aid, "rewrite", {"instruction": "court"})

    assert answered == (502, code)


@pytest.mark.parametrize(
    ("path", "body", "results", "status", "said"),
    [
        (
            "rewrite",
            None,
            [AgentError("drafting", FailureKind.OVERLOADED)],
            502,
            "agent drafting failed",
        ),
        (
            "rewrite",
            {"remarks": [REMARK | {"only_passage": True}] * 2},
            [],
            422,
            "Passages overlap",
        ),
        ("questions", None, [AgentError("drafting", FailureKind.OVERLOADED)], 502, "failed"),
        ("answers/1/variants", None, [AgentError("drafting", FailureKind.TIMEOUT)], 502, "failed"),
        ("answers/999/variants", {}, [], 404, "no such application or answer"),
        ("answers/999/variants/0", {}, [], 404, "no such application or answer"),
    ],
    ids=["rewrite-run", "passage", "question-run", "variants-run", "no-answer", "no-answer-pick"],
)
def test_any_other_refusal_says_try_again_and_its_sentence_goes_to_the_log(
    engine: Engine,
    data_dir: Path,
    caplog: pytest.LogCaptureFixture,
    path: str,
    body: dict[str, Any] | None,
    results: list[Any],
    status: int,
    said: str,
):
    aid = _filled(engine)
    before = _texts(engine)

    with client_with(data_dir, FakeBackend(results)) as client, caplog.at_level(logging.WARNING):
        answered = _post(client, aid, path, body)

    assert answered == (status, "refused_retry")
    assert said in caplog.text
    assert _texts(engine) == before
    if status == 502:  # what the application keeps is the technical sentence, as before
        assert said in (_draft_error(engine, aid) or "")


@pytest.mark.parametrize("path", ROUTES)
def test_with_the_watch_off_each_route_answers_its_code(engine: Engine, data_dir: Path, path: str):
    aid = _filled(engine)

    with client_with(data_dir) as client:
        assert _post(client, aid, path) == (503, "refused_watch_off")
