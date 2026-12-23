# pyright: reportPrivateUsage=false
"""Three variants of one drafted answer are drafted on request, and the one picked becomes the
answer (#1048). In the real app on a real database; the models are mocked."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import (
    NOT_JUDGED,
    WHY,
    Held,
    answer_labels,
    filled_application,
    stored_answer,
)
from chrome_reading import Chrome, get_application
from code_filling import (
    PLANNED,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    fill_actions,
    planned_application,
    post_form,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, FailureKind, Usage
from applai.models import AgentRun, Application

V1 = "Northwind relie 120 entrepôts : j'en ai prévu les délais de livraison."
V2 = "Mesurer avant de construire m'a fait prévoir les délais de 120 entrepôts."
V3 = "Je veux rejoindre Northwind pour prévoir les délais de ses livraisons."
VERSIONS = [(V1, "F3"), (V2, "F1"), (V3, "F2")]


def _varied(*versions: tuple[str, str]) -> list[AgentResult | Exception]:
    """Drafting's run writing field 5's three variants, each one sentence citing one fact, then
    its judge's, which fails."""
    output = {"variants": [[{"text": text, "facts": [fact]}] for text, fact in versions]}
    return [AgentResult(output=output, usage=Usage(model="claude-opus-5-5")), NOT_JUDGED]


def _url(client: TestClient, aid: int) -> str:
    answer_id = stored_answer(client.app.state.engine, aid, 5).id  # type: ignore[attr-defined]
    return f"/api/applications/{aid}/answers/{answer_id}/variants"


def _ask(client: TestClient, aid: int, **body: Any) -> Any:
    return client.post(_url(client, aid), json=body)


def _pick(client: TestClient, aid: int, n: int) -> Any:
    return client.post(f"{_url(client, aid)}/{n}")


def _stored(engine: Engine, aid: int) -> list[str] | None:
    """The texts of field 5's variants stored on the application; none when there are none."""
    variants = get_application(engine, aid).answer_variants or {}
    stored = variants.get(str(stored_answer(engine, aid, 5).id))
    return None if stored is None else [version["text"] for version in stored["versions"]]


def test_an_ask_stores_three_versions_each_citing_its_facts(tmp_path: Path, engine: Engine):
    backend = Chrome(*drafted_answers(), *_varied(*VERSIONS))

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        asked = _ask(client, aid, instruction="plus direct")

    assert asked.status_code == 200, asked.text
    cited = [
        (v["text"], [f["id"] for s in v["sentences"] for f in s["facts"]]) for v in asked.json()
    ]
    assert cited == [(V1, ["F3"]), (V2, ["F1"]), (V3, ["F2"])]
    assert all(f["text"] for v in asked.json() for s in v["sentences"] for f in s["facts"])
    assert _stored(engine, aid) == [V1, V2, V3]
    sent = json.loads(backend.specs[-2].input)
    assert sent["variants"] == {"field": 5, "text": WHY_TEXT, "instruction": "plus direct"}
    assert backend.specs[-2].json_schema["properties"]["variants"]["minItems"] == 3
    assert stored_answer(engine, aid, 5).text == WHY_TEXT  # picking none keeps it


def test_picking_the_second_makes_it_the_text_labels_it_once_clears_them_and_the_page_gets_it(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *_varied(*VERSIONS))

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        asked = _ask(client, aid)
        picked = _pick(client, aid, 1)
        fill = post_form(client, aid, PLANNED)

    assert (asked.status_code, picked.status_code) == (200, 200), picked.text
    answer = stored_answer(engine, aid, 5)
    assert (answer.text, answer.edited_text) == (V2, None)
    assert [s["facts"] for s in answer.sentences] == [["F1"]]
    assert answer_labels(engine, aid) == [("rejected", True, None, None)]
    assert _stored(engine, aid) is None
    assert fill_actions(fill) == [(*WHY, V2)]


ONE_LEFT = _varied((V1, "F3"), (V2, "F4"), (V3, "F99"))[0]  # F4 to confirm, F99 none


@pytest.mark.parametrize("failure", [ONE_LEFT, AgentError("drafting", FailureKind.OVERLOADED)])
def test_a_version_citing_no_valid_fact_is_dropped_with_one_left_the_ask_fails_storing_nothing(
    tmp_path: Path, engine: Engine, failure: AgentResult | Exception
):
    dropped = _varied((V1, "F3"), (V2, "F5"), (V3, "F2"))
    backend = Chrome(*drafted_answers(), LookupError("review"), failure, *dropped)

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        failed = _ask(client, aid)
        kept = (
            stored_answer(engine, aid, 5).text,
            _stored(engine, aid),
            get_application(engine, aid).draft_error,
        )
        nothing = post_form(client, aid, PLANNED)
        again = _ask(client, aid)

    assert failed.status_code == 502
    assert kept[:2] == (WHY_TEXT, None) and kept[2]
    assert nothing.json() == {"answer": "done", "actions": []}
    assert again.status_code == 200, again.text
    assert [v["text"] for v in again.json()] == _stored(engine, aid) == [V1, V3]
    assert stored_answer(engine, aid, 5).text == WHY_TEXT
    assert (answer_labels(engine, aid), get_application(engine, aid).draft_error) == ([], None)
    with Session(engine) as session:
        outcomes = session.scalars(select(AgentRun.outcome).where(AgentRun.agent == "drafting"))
        last = list(outcomes)[-1]
    assert last.startswith("refused: variant 2") and "F5" in last


def test_a_pick_after_the_variants_were_cleared_is_refused_409_and_changes_nothing(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), *_varied(*VERSIONS))

    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        never = _pick(client, aid, 0)
        _ask(client, aid)
        first = _pick(client, aid, 0)
        again = _pick(client, aid, 1)

    assert (never.status_code, first.status_code, again.status_code) == (409, 200, 409)
    assert stored_answer(engine, aid, 5).text == V1
    assert len(answer_labels(engine, aid)) == 1
    assert _stored(engine, aid) is None


def test_a_pick_on_a_form_code_does_not_fill_is_stored_accepted_and_hands_the_page_nothing(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), LookupError("review"), *_varied(*VERSIONS))

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        _ask(client, aid)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = datetime.now(UTC)
        before = get_application(engine, aid).filled_fields
        picked = _pick(client, aid, 2)
        again = _pick(client, aid, 2)
        page = post_form(client, aid, PLANNED)

    assert (picked.status_code, again.status_code) == (200, 409), picked.text
    answer = stored_answer(engine, aid, 5)
    assert (answer.text, answer.status) == (V3, "accepted")
    assert (_stored(engine, aid), len(answer_labels(engine, aid))) == (None, 1)
    assert page.json()["actions"] == []
    assert get_application(engine, aid).filled_fields == before


def test_two_asks_at_once_on_one_answer_one_runs_and_the_other_is_refused(
    tmp_path: Path, engine: Engine
):
    backend = Held(*drafted_answers(), *_varied(*VERSIONS))

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = planned_application(client, engine)
        backend.free.clear()
        first = pool.submit(_ask, client, aid)
        try:
            assert backend.drafting.wait(10)
            second = _ask(client, aid, instruction="plus court")
        finally:
            backend.free.set()
        done = first.result(30)

    assert (done.status_code, second.status_code) == (200, 409)
    assert _stored(engine, aid) == [V1, V2, V3]
    assert agent_names(backend).count("drafting") == 2  # the first Drafting, and one ask


def test_a_pick_renders_the_text_again_not_the_one_shown_when_asked(tmp_path: Path, engine: Engine):
    backend = Chrome(*drafted_answers(), LookupError("review"), *_varied(*VERSIONS))

    with code_fill_client(tmp_path, backend) as client:
        aid = filled_application(client, engine)
        _ask(client, aid)
        with Session(engine) as session, session.begin():  # as if its closing changed since
            application = session.get_one(Application, aid)
            stored = json.loads(json.dumps(application.answer_variants))
            for one in stored.values():
                one["versions"][1]["text"] = "stale"
            application.answer_variants = stored
        picked = _pick(client, aid, 1)

    assert picked.status_code == 200, picked.text
    assert stored_answer(engine, aid, 5).text == V2
