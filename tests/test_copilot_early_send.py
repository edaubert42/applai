"""What the candidate sends, or the page they turn, before applAI filled the form (ADR 0024): the
send is recorded once from any state, nothing moves the application back, and code types nothing on
a page they turned to."""

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import filled_result
from chrome_reading import CV, EXTENSION, NAME, Chrome, form_read, get_application
from code_filling import (
    IDENTITY,
    IDENTITY_HELD,
    PLANNED,
    agent_names,
    code_fill_client,
    drafted_answers,
    fill_actions,
    overlapping_calls,
    planned_application,
    post_form,
    read_field,
    read_locks,
    report_fills,
    start_code_fill,
    state_moves,
)
from code_filling import engine as code_engine  # fixture
from copilot_sending import EXT, PAGE1, Env, autonomy_levels, copilot_post, sending_app
from copilot_sending import env as env  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentSpec, FakeBackend
from applai.models import Label

__all__ = ["code_engine"]
EARLY: dict[str, dict[str, Any]] = {
    "created": {"form_fields": None},
    "form_captured": {},
    "drafted": {},
    "answers_checked": {},
    "failed": {"fill_error": "fill_agent_failed"},
    "tab_left": {"fill_error": "fill_tab_left", "lock_tab": None, "lock_set_at": None},
}


def _early(engine: Engine, name: str) -> tuple[int, str]:
    state = name if name not in ("failed", "tab_left") else "answers_checked"
    return sending_app(engine, state, **EARLY[name])


def _labels(engine: Engine, aid: int) -> list[tuple[str, str]]:
    query = select(Label.level, Label.decision).where(Label.application_id == aid)
    with Session(engine) as session:
        return [(row.level, row.decision) for row in session.execute(query)]


def _status(client: TestClient, url: str) -> tuple[str, bool, str | None]:
    status = client.get("/api/browser/copilot", params={"url": url}).json()
    return status["state"], status["send_unconfirmed"], status["send_read_error"]


@pytest.mark.parametrize("name", EARLY)
def test_a_confirmed_send_before_filled_is_recorded_once_with_no_label_on_the_answers(
    env: Env, name: str
):
    _, engine, _, client, written = env
    aid, url = _early(engine, name)
    before = get_application(engine, aid).state
    posts: list[tuple[str, dict[str, Any] | None]] = [
        ("fields", {"fields": PAGE1}),
        ("sent", {"fields": PAGE1}),
        ("sent", {}),
        ("sent-by-hand", None),
        ("unconfirmed", {}),
    ]
    assert [copilot_post(client, aid, route, body) for route, body in posts] == [204] * 5
    assert _status(client, url) == ("sent", False, None)
    assert (written, state_moves(engine, aid)) == ([aid], [(before, "sent", "candidate")])
    assert _labels(engine, aid) == [("application", "sent")]
    assert autonomy_levels(client)["answers"] == (0, 0)
    read = get_application(engine, aid).copilot_fields
    assert read is not None and [f["label"] for f in read[0]["fields"]] == ["Nom", "Ville", "CV"]


@pytest.mark.parametrize("name", EARLY)
def test_an_unconfirmed_send_before_filled_moves_nothing_until_the_candidate_says_it_went(
    env: Env, name: str
):
    _, engine, _, client, written = env
    aid, url = _early(engine, name)
    before = get_application(engine, aid).state
    assert copilot_post(client, aid, "unconfirmed", {"read_error": True}) == 204
    assert (_status(client, url), written) == ((before, True, "send_not_read"), [])
    assert copilot_post(client, aid, "sent-by-hand") == 204
    assert (_status(client, url)[:2], written) == (("sent", False), [aid])


@pytest.mark.parametrize("name", ["created", "answers_checked"])
def test_two_reports_of_one_send_at_once_record_one(env: Env, name: str):
    _, engine, _, client, written = env
    aid, url = _early(engine, name)
    codes = overlapping_calls(
        client,
        lambda: copilot_post(client, aid, "sent", {"fields": PAGE1}),
        lambda: copilot_post(client, aid, "sent-by-hand"),
        lambda: copilot_post(client, aid, "unconfirmed", {"fields": PAGE1}),
    )
    assert codes == [204] * 3
    assert _status(client, url)[:2] == ("sent", False)
    assert (written, len(state_moves(engine, aid)), len(_labels(engine, aid))) == ([aid], 1, 1)


def test_two_pages_read_at_once_are_both_kept(env: Env):
    _, engine, _, client, _ = env
    aid = _early(engine, "form_captured")[0]

    def turn(label: str) -> int:
        page = {"fields": [{"label": label, "value": "x"}]}
        return copilot_post(client, aid, "fields", page)

    assert overlapping_calls(client, lambda: turn("Nom"), lambda: turn("Ville")) == [204, 204]
    read = get_application(engine, aid).copilot_fields or []
    assert sorted(f["label"] for page in read for f in page["fields"]) == ["Nom", "Ville"]


class _SentDuring(Chrome):
    """The models: the candidate sends while the agent named runs."""

    def __init__(self, agent: str, *results: AgentResult) -> None:
        super().__init__(*results)
        self.agent = agent
        self.send: Callable[[], int] = lambda: 0

    def run(self, spec: AgentSpec) -> AgentResult:
        result = super().run(spec)
        if spec.name == self.agent:
            assert self.send() == 204
        return result


def _stays_sent(client: TestClient, engine: Engine, aid: int, backend: FakeBackend) -> None:
    """Whatever starts an agent on an application: none does, and it stays sent."""
    ran = agent_names(backend)
    read_locks(client)
    assert post_form(client, aid).status_code == 409
    assert report_fills(client, aid, IDENTITY_HELD).status_code == 409
    for route in ("fill", "fill-again", "retry-capture", "resume-capture"):
        assert client.post(f"/api/applications/{aid}/{route}").status_code == 409, route
    application = get_application(engine, aid)
    assert (application.state, agent_names(backend)) == ("sent", ran)
    assert (application.draft_error, application.fill_error) == (None, None)
    assert state_moves(engine, aid)[-1][1:] == ("sent", "candidate")


@pytest.mark.parametrize("agent", ["drafting", "drafting_judge"])
def test_a_send_while_drafting_runs_is_kept_and_nothing_starts_after(
    tmp_path: Path, code_engine: Engine, agent: str
):
    backend = _SentDuring(agent, *drafted_answers())
    with code_fill_client(tmp_path, backend) as client:
        aid = start_code_fill(client)
        backend.send = lambda: copilot_post(client, aid, "sent", {}, headers=EXTENSION)
        assert fill_actions(post_form(client, aid, PLANNED)) == IDENTITY
        _stays_sent(client, code_engine, aid, backend)


def test_a_send_while_the_form_reader_reads_is_kept_and_nothing_starts_after(
    tmp_path: Path, code_engine: Engine
):
    backend = _SentDuring("form_reader", form_read(NAME, CV))
    with code_fill_client(tmp_path, backend) as client:
        backend.send = lambda: copilot_post(client, 1, "sent", {}, headers=EXTENSION)
        aid = start_code_fill(client, code_fill=None)
        assert aid == 1
        _stays_sent(client, code_engine, aid, backend)
    assert get_application(code_engine, aid).form_fields is None


def test_a_send_while_the_form_filler_fills_is_kept_and_nothing_starts_after(
    tmp_path: Path, code_engine: Engine
):
    backend = _SentDuring("form_filler", *drafted_answers(), filled_result())
    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, code_engine)
        backend.send = lambda: copilot_post(client, aid, "sent", {}, headers=EXTENSION)
        left = IDENTITY_HELD | {4: "not_held", 5: "held", 6: "held"}
        assert report_fills(client, aid, left).status_code == 204
        read_locks(client)
        assert "form_filler" in agent_names(backend)
        _stays_sent(client, code_engine, aid, backend)


PAGE_2 = [read_field("Nom", "text"), read_field("Lien avec vous", "text")]  # a referee's


def test_a_page_the_candidate_turned_to_gets_no_action_of_the_one_left_which_goes_on_once_back(
    tmp_path: Path, code_engine: Engine
):
    with code_fill_client(tmp_path, FakeBackend(drafted_answers())) as client:
        aid = planned_application(client, code_engine)
        assert report_fills(client, aid, {0: "held", 2: "held"}).status_code == 204
        page = {"fields": [{"label": "Prénom", "value": "Jeanne"}]}
        assert copilot_post(client, aid, "fields", page, headers=EXTENSION) == 204
        answer = post_form(client, aid, PAGE_2).json()
        assert (answer["answer"], answer.get("actions", [])) == ("done", [])
        assert get_application(code_engine, aid).state == "answers_checked"
        back = fill_actions(post_form(client, aid, PLANNED))
        assert [field for field, *_ in back] == [1, 3, 4, 5, 6]  # those held are typed once


def _codes(client: TestClient, aid: int, *posts: tuple[str, dict[str, Any]]) -> list[int]:
    url = f"/api/browser/locks/{aid}"
    return [client.post(url + route, json=body, headers=EXT).status_code for route, body in posts]


def test_a_copilot_tab_an_agent_comes_to_is_locked_anew_before_its_first_action(env: Env):
    _, engine, watch, client, _ = env
    aid = _early(engine, "answers_checked")[0]
    tab: dict[str, Any] = {"tab_id": 812}

    def state() -> dict[str, Any]:
        return client.get(f"/api/browser/locks/{aid}").json()

    assert state()["status"] == "set"  # its lock let the candidate's clicks through until now
    with watch.runner._observed("form_filler", aid):  # pyright: ignore[reportPrivateUsage]
        assert _codes(client, aid, ("", tab)) == [204]  # the agent's hook, before it acts
        assert state()["status"] == "pending"
        assert _codes(client, aid, ("/set", tab)) == [204]  # a sync of before the agent
        assert state()["status"] == "pending"
        assert _codes(client, aid, ("/set", tab | {"working": True})) == [204]
        assert state()["status"] == "set"
        assert _codes(client, aid, ("/failure", tab | {"reason": "left_site"})) == [204]
        assert state() == {"status": "failed", "tab_id": None, "working": True}
    assert state() == {"status": "failed", "tab_id": None}
