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
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_adjust import _redrafted, _rewrite  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_code_fill import (  # type: ignore[import-not-found]
    EXTENSION,
    TAB,
    WHY_TEXT,
    Chrome,
    _client,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _filler_inputs,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _locks,  # pyright: ignore[reportPrivateUsage]
    _overlapping,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import engine as code_fill_engine  # type: ignore[import-not-found]  # noqa: F401  # pyright: ignore[reportUnusedImport]
from test_code_fill_pages import (  # type: ignore[import-not-found]
    _post,  # pyright: ignore[reportPrivateUsage]
    _start_workday,  # pyright: ignore[reportPrivateUsage]
)
from test_filling_cv import _sources  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.agents import AgentResult, AgentSpec, Usage
from applai.form.fill_queue import left_to_agent
from applai.form.sections import FILLING_MODEL

WORK = "Expérience professionnelle"
TITLE = _field("Intitulé du poste", "text") | {"section": WORK}
COMPANY = _field("Entreprise", "text") | {"section": WORK}
WHY = "Pourquoi Northwind ?"
READ = [TITLE, COMPANY, _field("Prénom", "text"), _field(WHY, "textarea")]  # one block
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
    _sources(tmp_path, "fr")
    return code_fill_engine


def _planned(client: TestClient, engine: Engine) -> int:
    """« My Experience » read by code with one job, drafted, planned with 3 jobs."""
    aid = _start_workday(client)
    assert _fills(_post(client, aid, READ)) == [(2, "Prénom", "Jeanne")]  # in the page's read
    application = _get(engine, aid)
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
    with _client(tmp_path, _models()) as client:
        aid = _planned(client, engine)
        fill = _post(client, aid, READ)

    assert fill.json()["answer"] == "fill"
    assert _fills(fill) == PLANNED


def test_every_block_held_leaves_nothing_to_the_agent_and_the_page_turns_with_no_form_filler(
    tmp_path: Path, engine: Engine
):
    backend = _models()

    with _client(tmp_path, backend) as client:
        aid = _planned(client, engine)
        held = _carry(client, aid, _post(client, aid, READ))
        _locks(client)
        turn = _post(client, aid, READ)
        _locks(client)

    application = _get(engine, aid)
    assert held.status_code == 204
    assert left_to_agent(application) == []
    assert turn.json() == {"answer": "turn", "actions": []}
    assert application.code_fill_reports == {f"1:{i}": "held" for i in range(8)}
    assert "form_filler" not in [spec.name for spec in backend.specs]


def test_a_block_not_held_is_all_the_form_filler_is_given(tmp_path: Path, engine: Engine):
    backend = _models()  # the form_filler finds no result: it fails, after its start

    with _client(tmp_path, backend) as client:
        aid = _planned(client, engine)
        report = _carry(client, aid, _post(client, aid, READ), {4: "not_held"})
        _locks(client)
        after = _post(client, aid, READ)

    assert report.status_code == 204
    [sent] = _filler_inputs(backend)
    third = {"field": 4, "label": TITLE["label"], "kind": "fill", "value": "Stagiaire data"}
    assert sent["actions"] == [third]
    assert after.json()["answer"] != "turn"


def test_two_overlapping_reports_on_blocks_two_and_three_are_both_kept(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, _models()) as client:
        aid = _planned(client, engine)
        actions = _post(client, aid, READ).json()["actions"]
        answers = _overlapping(
            client,
            lambda: _carry(client, aid, actions[2:4]),  # the second job
            lambda: _carry(client, aid, actions[4:6]),  # the third
        )
        left = _post(client, aid, READ)

    assert [answer.status_code for answer in answers] == [204, 204]
    assert _get(engine, aid).code_fill_reports == {f"1:{i}": "held" for i in range(2, 6)}
    assert _fills(left) == [*PLANNED[:2], *PLANNED[6:]]


def test_an_answer_adjusted_after_the_blocks_were_added_is_sent_again_at_its_index(
    tmp_path: Path, engine: Engine
):
    backend = _models(drafting=_redrafted(3, NEW_WHY)[:1])

    with _client(tmp_path, backend) as client:
        aid = _planned(client, engine)
        _carry(client, aid, _post(client, aid, READ))
        rewrite = _rewrite(client, aid, 3, "120 entrepôts", "nomme Northwind")
        fill = _post(client, aid, READ)

    assert rewrite.status_code == 200, rewrite.text
    assert _fills(fill) == [(7, WHY, NEW_WHY)]
    reports = _get(engine, aid).code_fill_reports
    assert reports == {f"1:{i}": "held" for i in range(7)}


def test_a_fill_answered_before_the_plan_and_reported_after_it_keeps_no_report_on_a_block(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, _models()) as client:
        aid = _start_workday(client)
        early = _post(client, aid, READ)  # Prénom at 2 in the read; the plan is stored after it
        late = _carry(client, aid, early)  # 2 is now the second job's title
        kept = _get(engine, aid).code_fill_reports
        fill = _post(client, aid, READ)

    assert (late.status_code, kept) == (204, {})
    assert _fills(fill) == PLANNED  # Prénom sent again, at its index in the fields to fill


def test_a_report_posted_while_the_page_is_drafted_is_kept_at_its_field_once_planned(
    tmp_path: Path, engine: Engine
):
    hold = threading.Event()
    backend = _models(hold)

    with _client(tmp_path, backend) as client, ThreadPoolExecutor(1) as pool:
        aid = _start_workday(client)
        first = pool.submit(_post, client, aid, READ)  # answered once Drafting and the plan end
        try:
            assert backend.drafting.wait(10)
            report = _carry(client, aid, _post(client, aid, READ))  # Prénom, at 2 in the read
            before = _get(engine, aid).code_fill_reports
        finally:
            hold.set()
        first.result(30)
        fill = _post(client, aid, READ)

    assert (report.status_code, before) == (204, {"1:2": "held"})
    assert _get(engine, aid).code_fill_reports == {"1:6": "held"}
    assert _fills(fill) == [*BLOCKS, (7, WHY, WHY_TEXT)]
