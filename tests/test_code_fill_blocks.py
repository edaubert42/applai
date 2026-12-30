"""Code fill on a Workday page whose plan adds blocks to a section (#1127): code fills every block,
keeps each report by its page and its index among the page's fields to fill, and the form_filler
gets only what did not hold. In the real app on a real database; the models are mocked.

Paths that set or read a report covered here: a report before the plan (re-keyed when it is
stored), one answered before the plan but posted after it (dropped), two overlapping reports, an
answer adjusted later (refill). Retry, reopen, the supervisor, a join and a failed plan are in
test_code_fill.py and test_code_fill_pages.py."""

import threading
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import redrafted, rewrite_answer
from chrome_reading import EXTENSION, Chrome, get_application
from code_filling import (
    OTHER_TAB,
    PAGE,
    TAB,
    WHY_TEXT,
    code_fill_client,
    fill_actions,
    filler_inputs,
    overlapping_calls,
    post_form,
    read_field,
    read_locks,
)
from code_filling import engine as code_fill_engine  # noqa: F401  # pyright: ignore[reportUnusedImport]
from demo_cv import demo_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from workday_pages import APPLY, JOB, post_workday_page, start_workday

from applai.agents import AgentResult, AgentSpec, Usage
from applai.form.fill_queue import left_to_agent
from applai.form.sections import FILLING_MODEL
from applai.models import Application

WORK = "Expérience professionnelle"
TITLE = read_field("Intitulé du poste", "text") | {"section": WORK}
COMPANY = read_field("Entreprise", "text") | {"section": WORK}
WHY = "Pourquoi Northwind ?"
READ = [TITLE, COMPANY, read_field("Prénom", "text"), read_field(WHY, "textarea")]  # one block
JOBS = [
    ("experience[0]", "Ingénieure data", "Transports Exemple"),
    ("experience[1].roles[0]", "Data analyst", "Énergie Exemple"),
    ("experience[1].roles[1]", "Stagiaire data", "Énergie Exemple"),
]
# The fields to fill: 3 blocks at 0, 2 and 4, then Prénom at 6 and the question at 7.
BLOCKS = [
    (2 * n + k, field["label"], job[1 + k])
    for n, job in enumerate(JOBS)
    for k, field in enumerate(READ[:2])
]
PLANNED = [*BLOCKS, (6, "Prénom", "Jeanne"), (7, WHY, WHY_TEXT)]
NEW_WHY = "Northwind relie 120 entrepôts : j'en ai prévu les délais de livraison."


class _Models(Chrome):
    """The models, each agent's results in order; one with none left fails (a LookupError)."""

    def __init__(self, hold: threading.Event | None = None, **results: list[Any]) -> None:
        super().__init__()
        self.queues, self.hold = {name: deque(r) for name, r in results.items()}, hold
        self.drafting = threading.Event()  # set as Drafting starts, which hold then holds

    def run(self, spec: AgentSpec) -> AgentResult:
        queue = self.queues.get(spec.name)
        if not queue:
            return super().run(spec)
        self.specs.append(spec)
        if spec.name == "drafting":
            self.drafting.set()
            if self.hold is not None:
                self.hold.wait()
        result = queue.popleft()
        if isinstance(result, Exception):
            raise result
        return result


def _models(hold: threading.Event | None = None, **more: list[Any]) -> _Models:
    """Drafting's answer to the question, its judge's, and the filling agent's 3 jobs."""
    drafted = {"answers": {"3": [{"text": WHY_TEXT, "facts": ["F3"]}]}}
    judged = {"verdicts": [{"supported": True, "reason": None}]}
    jobs = [{"entry": e, "values": {"0": title, "1": company}} for e, title, company in JOBS]
    first = AgentResult(output=drafted, usage=Usage(model="claude-opus-5-5"))
    return _Models(
        hold,
        drafting=[first, *more.pop("drafting", [])],
        drafting_judge=[AgentResult(output=judged, usage=Usage(model="claude-haiku-5-5"))],
        filling=[AgentResult(output={"sections": {"0": jobs}}, usage=Usage(model=FILLING_MODEL))],
        **more,
    )


@pytest.fixture
def engine(code_fill_engine: Engine, tmp_path: Path) -> Engine:  # noqa: F811
    """test_code_fill's, with the demo CV source the filling agent plans the jobs from."""
    demo_cv_sources(tmp_path, "fr")
    return code_fill_engine


def _planned(client: TestClient, engine: Engine) -> int:
    """« My Experience » read by code with one job, drafted, planned with 3 jobs."""
    aid = start_workday(client)
    assert fill_actions(post_workday_page(client, aid, READ)) == [
        (2, "Prénom", "Jeanne")
    ]  # in the page's read
    application = get_application(engine, aid)
    assert (application.state, application.fill_error) == ("answers_checked", None)
    assert len(application.fill_fields or []) == 8
    return aid


def _carry(client: TestClient, aid: int, fill: Any, outcomes: dict[int, str] | None = None) -> Any:
    """Report each action of a fill (an answer, or its actions) as the extension does: its
    field, its label and what it gave, held unless outcomes says otherwise."""
    given: list[dict[str, Any]] = fill.json()["actions"] if hasattr(fill, "json") else fill
    outcome = outcomes or {}
    actions: list[dict[str, Any]] = [
        {"field": a["field"], "label": a["label"], "outcome": outcome.get(a["field"], "held")}
        for a in given
    ]
    body = {"tab_id": TAB, "actions": actions}
    return client.post(f"/api/browser/code-fills/{aid}/filled", json=body, headers=EXTENSION)


def test_a_page_read_with_one_job_planned_with_three_is_answered_every_block_at_its_index(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, _models()) as client:
        aid = _planned(client, engine)
        fill = post_workday_page(client, aid, READ)

    assert fill.json()["answer"] == "fill"
    assert fill_actions(fill) == PLANNED


def test_every_block_held_leaves_nothing_to_the_agent_and_the_page_turns_with_no_form_filler(
    tmp_path: Path, engine: Engine
):
    backend = _models()

    with code_fill_client(tmp_path, backend) as client:
        aid = _planned(client, engine)
        held = _carry(client, aid, post_workday_page(client, aid, READ))
        read_locks(client)
        turn = post_workday_page(client, aid, READ)
        read_locks(client)

    application = get_application(engine, aid)
    assert held.status_code == 204
    assert left_to_agent(application) == []
    assert turn.json() == {"answer": "turn", "actions": []}
    assert application.code_fill_reports == {f"1:{i}": "held" for i in range(8)}
    assert "form_filler" not in [spec.name for spec in backend.specs]


def test_a_block_not_held_is_all_the_form_filler_is_given(tmp_path: Path, engine: Engine):
    backend = _models()  # the form_filler finds no result: it fails, after its start

    with code_fill_client(tmp_path, backend) as client:
        aid = _planned(client, engine)
        report = _carry(client, aid, post_workday_page(client, aid, READ), {4: "not_held"})
        read_locks(client)
        after = post_workday_page(client, aid, READ)

    assert report.status_code == 204
    [sent] = filler_inputs(backend)
    third = {"field": 4, "label": TITLE["label"], "kind": "fill", "value": "Stagiaire data"}
    assert sent["actions"] == [third]
    assert after.json()["answer"] != "turn"


def test_two_overlapping_reports_on_blocks_two_and_three_are_both_kept(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, _models()) as client:
        aid = _planned(client, engine)
        actions = post_workday_page(client, aid, READ).json()["actions"]
        answers = overlapping_calls(
            client,
            lambda: _carry(client, aid, actions[2:4]),  # the second job
            lambda: _carry(client, aid, actions[4:6]),  # the third
        )
        left = post_workday_page(client, aid, READ)

    assert [answer.status_code for answer in answers] == [204, 204]
    assert get_application(engine, aid).code_fill_reports == {f"1:{i}": "held" for i in range(2, 6)}
    assert fill_actions(left) == [*PLANNED[:2], *PLANNED[6:]]


def test_an_answer_adjusted_after_the_blocks_were_added_is_sent_again_at_its_index(
    tmp_path: Path, engine: Engine
):
    backend = _models(drafting=redrafted(3, NEW_WHY)[:1])

    with code_fill_client(tmp_path, backend) as client:
        aid = _planned(client, engine)
        _carry(client, aid, post_workday_page(client, aid, READ))
        rewrite = rewrite_answer(client, aid, 3, "120 entrepôts", "nomme Northwind")
        fill = post_workday_page(client, aid, READ)

    assert rewrite.status_code == 200, rewrite.text
    assert fill_actions(fill) == [(7, WHY, NEW_WHY)]
    reports = get_application(engine, aid).code_fill_reports
    assert reports == {f"1:{i}": "held" for i in range(7)}


@pytest.mark.parametrize("failed", ["plan", "fill"])
def test_an_edit_saved_before_a_failure_is_typed_in_another_tab_once_planned_again_with_blocks(
    tmp_path: Path, engine: Engine, failed: str
):
    backend = _models()
    backend.queues["filling"] *= 2
    saved = [{"fields": [{"label": "Prénom", "value": "Jeannette"}]}]
    click = {"url": JOB, "html": PAGE, "tab_id": OTHER_TAB, "language": "fr", "photo": "auto"}

    with code_fill_client(tmp_path, backend) as client:
        aid = _planned(client, engine)
        with Session(engine) as session, session.begin():
            app = session.get_one(Application, aid)
            app.fill_error, app.copilot_saved = "timeout", saved
            if failed == "plan":
                app.fill_plan = app.fill_fields = None
        clicked = client.post(
            "/api/browser/copilot", json=click | {"code_fill": True}, headers=EXTENSION
        )
        fill = post_form(client, aid, READ, OTHER_TAB, url=APPLY, send=False)

    assert clicked.status_code == 202, clicked.text
    assert fill_actions(fill) == [*BLOCKS, (6, "Prénom", "Jeannette"), (7, WHY, WHY_TEXT)]


def test_a_fill_answered_before_the_plan_and_reported_after_it_keeps_no_report_on_a_block(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, _models()) as client:
        aid = start_workday(client)
        early = post_workday_page(
            client, aid, READ
        )  # Prénom at 2 in the read; the plan is stored after it
        late = _carry(client, aid, early)  # 2 is now the second job's title
        kept = get_application(engine, aid).code_fill_reports
        fill = post_workday_page(client, aid, READ)

    assert (late.status_code, kept) == (204, {})
    assert fill_actions(fill) == PLANNED  # Prénom sent again, at its index in the fields to fill


def test_a_report_posted_while_the_page_is_drafted_is_kept_at_its_field_once_planned(
    tmp_path: Path, engine: Engine
):
    hold = threading.Event()
    backend = _models(hold)

    with code_fill_client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = start_workday(client)
        first = pool.submit(
            post_workday_page, client, aid, READ
        )  # answered once Drafting and the plan end
        try:
            assert backend.drafting.wait(10)
            report = _carry(
                client, aid, post_workday_page(client, aid, READ)
            )  # Prénom, at 2 in the read
            before = get_application(engine, aid).code_fill_reports
        finally:
            hold.set()
        first.result(30)
        fill = post_workday_page(client, aid, READ)

    assert (report.status_code, before) == (204, {"1:2": "held"})
    assert get_application(engine, aid).code_fill_reports == {"1:6": "held"}
    assert fill_actions(fill) == [*BLOCKS, (7, WHY, WHY_TEXT)]
