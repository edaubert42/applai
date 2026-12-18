"""Code fill on Workday (ADR 0019): a page whose plan holds whole is turned, the next page read
joins the form and goes through its own answers gate, up to the page showing « Submit ». In the
real app on a real database; the models are mocked."""

import json
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_code_fill import (  # type: ignore[import-not-found]
    ALL_HELD,
    EXTENSION,
    FILLED,
    FORM,
    IDENTITY,
    IDENTITY_HELD,
    PLANNED,
    TAB,
    URL,
    WHY_TEXT,
    Chrome,
    _agents,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _locks,  # pyright: ignore[reportPrivateUsage]
    _moves,  # pyright: ignore[reportPrivateUsage]
    _overlapping,  # pyright: ignore[reportPrivateUsage]
    _planned,  # pyright: ignore[reportPrivateUsage]
    _report,  # pyright: ignore[reportPrivateUsage]
)
from test_code_fill import _drafted as base_drafted  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.agents import AgentResult, AgentSpec, Usage

JOB = "https://northwind.wd3.myworkdayjobs.com/fr-FR/Careers/job/Paris/Data-Engineer_R100"
APPLY = f"{JOB}/apply/applyManually"
POSTING = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Northwind relie les entrepôts.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Northwind"},
}
PAGE = f'<script type="application/ld+json">{json.dumps(POSTING)}</script><p>Northwind</p>'
IDENTITY_PAGE = FORM[:4]  # « My Information »
QUESTION_PAGE = [_field("Pourquoi Northwind ?", "textarea")]  # the site's own question
JOINED = ("answers_checked", "form_captured", "form_capture")
BROKEN = "skills: [Python, SQL\n"  # never closed: applAI cannot read it


def _drafted() -> list[AgentResult]:
    """Drafting's run on the question page, the form's field 4, then its judge's."""
    answers = {"4": [{"text": WHY_TEXT, "facts": ["F3"]}]}
    judged = {"verdicts": [{"supported": True, "reason": None}]}
    return [
        AgentResult(output={"answers": answers}, usage=Usage(model="claude-opus-5-5")),
        AgentResult(output=judged, usage=Usage(model="claude-haiku-5-5")),
    ]


@pytest.fixture
def engine(scanned_engine: Engine, tmp_path: Path) -> Engine:
    """The demo profile with a fixed CV, as test_code_fill's."""
    write_profile_without_cv_sources(tmp_path)
    with (tmp_path / "profile.yaml").open("a", encoding="utf-8") as profile:
        profile.write("\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(b"%PDF-1.4 fictional CV of Jeanne Dupont")
    return scanned_engine


def _start_workday(client: TestClient) -> int:
    body = {"url": JOB, "html": PAGE, "tab_id": TAB, "language": "fr", "photo": "auto"}
    body |= {"code_fill": True}
    started = client.post("/api/browser/copilot", json=body, headers=EXTENSION)
    assert started.status_code == 202, started.text
    return started.json()["application_id"]


def _post(client: TestClient, aid: int, fields: list[dict[str, Any]], send: bool = False) -> Any:
    body = {"tab_id": TAB, "url": APPLY, "fields": fields, "send": send, "google_sign_in": False}
    return client.post(f"/api/browser/code-fills/{aid}", json=body, headers=EXTENSION)


def _answer(posted: Any) -> str:
    assert posted.status_code == 200, posted.text
    return posted.json()["answer"]


def _turned(client: TestClient, aid: int) -> None:
    """« My Information » filled by code, its report held, then turned."""
    assert _fills(_post(client, aid, IDENTITY_PAGE)) == IDENTITY
    assert _report(client, aid, IDENTITY_HELD).status_code == 204
    _locks(client)  # no form_filler: code turns the page
    assert _answer(_post(client, aid, IDENTITY_PAGE)) == "turn"


def _stored(fields: list[dict[str, Any]], page: int) -> list[dict[str, Any]]:
    return [{k: v for k, v in f.items() if v is not None} | {"page": page} for f in fields]


def test_a_workday_form_is_filled_page_after_page_up_to_the_page_that_shows_submit(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*_drafted())  # Review finds no result: it fails, after its one start

    with _client(tmp_path, backend) as client:
        aid = _start_workday(client)
        _turned(client, aid)
        joined = _answer(_post(client, aid, QUESTION_PAGE))  # Drafting and the plan run after it
        fill = _post(client, aid, QUESTION_PAGE)
        held = _report(client, aid, {0: "held"})
        state = _get(engine, aid).state
        _locks(client)
        done = _answer(_post(client, aid, [], send=True))  # « Review », showing « Submit »
        after = _answer(_post(client, aid, [], send=True))

    application = _get(engine, aid)
    assert joined == "wait"
    assert _fills(fill) == [(0, "Pourquoi Northwind ?", WHY_TEXT)]  # at its index in the page
    assert (held.status_code, state) == (204, "answers_checked")
    assert (done, after) == ("done", "done")
    assert application.form_fields == _stored(IDENTITY_PAGE, 1) + _stored(QUESTION_PAGE, 2)
    assert _moves(engine, aid).count(JOINED) == 1
    assert _moves(engine, aid).count(FILLED) == 1
    assert application.filled_fields == [
        {"field": i, "value": value, "file": None, "unfilled": None} for i, _, value in IDENTITY
    ] + [{"field": 4, "value": WHY_TEXT, "file": None, "unfilled": None}]
    assert application.code_fill_reports == {str(i): "held" for i in range(5)}
    assert _agents(backend) == ["drafting", "drafting_judge", "review"]  # no form_filler


class _BreaksWorkday(Chrome):
    """The models, workday.yaml broken while Drafting runs: the plan after it fails."""

    def __init__(self, data_dir: Path, *results: AgentResult) -> None:
        super().__init__(*results)
        self.data_dir = data_dir

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting":
            (self.data_dir / "workday.yaml").write_text(BROKEN, encoding="utf-8")
        return super().run(spec)


def test_a_page_whose_plan_fails_keeps_its_error_never_turns_and_its_next_post_plans_it_again(
    tmp_path: Path, engine: Engine
):
    backend = _BreaksWorkday(tmp_path, *_drafted())

    with _client(tmp_path, backend) as client:
        aid = _start_workday(client)
        _turned(client, aid)
        _post(client, aid, QUESTION_PAGE)
        failed = _get(engine, aid)
        broken = _answer(_post(client, aid, QUESTION_PAGE))  # planned again: it fails again
        kept = _get(engine, aid)
        (tmp_path / "workday.yaml").unlink()  # the candidate removes it
        planned = _answer(_post(client, aid, QUESTION_PAGE))
        fill = _post(client, aid, QUESTION_PAGE)

    application = _get(engine, aid)
    assert (failed.state, failed.fill_plan) == ("answers_checked", None)
    assert "workday.yaml" in (failed.fill_error or "")
    assert broken == "done"  # no turn
    assert (kept.state, kept.fill_error, kept.form_fields) == (
        "answers_checked",
        failed.fill_error,
        failed.form_fields,
    )
    assert planned == "done"  # planned again, in the background: no turn
    assert _fills(fill) == [(0, "Pourquoi Northwind ?", WHY_TEXT)]
    assert application.form_fields == _stored(IDENTITY_PAGE, 1) + _stored(QUESTION_PAGE, 2)
    assert (application.fill_error, _moves(engine, aid).count(JOINED)) == (None, 1)
    assert _agents(backend) == ["drafting", "drafting_judge"]  # drafted once


def test_the_same_page_posted_twice_at_once_is_stored_once_and_drafted_once(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*_drafted())

    with _client(tmp_path, backend) as client:
        aid = _start_workday(client)
        _turned(client, aid)
        answers = _overlapping(
            client,
            lambda: _post(client, aid, QUESTION_PAGE),
            lambda: _post(client, aid, QUESTION_PAGE),
        )

    application = _get(engine, aid)
    assert [_answer(answer) for answer in answers] == ["wait", "wait"]
    assert application.form_fields == _stored(IDENTITY_PAGE, 1) + _stored(QUESTION_PAGE, 2)
    assert _moves(engine, aid).count(JOINED) == 1
    assert _agents(backend) == ["drafting", "drafting_judge"]


@pytest.mark.parametrize("fields", [PLANNED, QUESTION_PAGE])
def test_a_form_off_workday_is_never_answered_turn_and_no_read_joins_it(
    tmp_path: Path, engine: Engine, fields: list[dict[str, Any]]
):
    with _client(tmp_path, Chrome(*base_drafted())) as client:
        aid = _planned(client, engine)
        _report(client, aid, ALL_HELD)
        body = {"tab_id": TAB, "url": URL, "fields": fields, "send": False, "google_sign_in": False}
        posted = client.post(f"/api/browser/code-fills/{aid}", json=body, headers=EXTENSION)

    application = _get(engine, aid)
    assert _answer(posted) == "done"
    assert (application.state, len(application.form_fields or [])) == ("filled", len(PLANNED))
    assert JOINED not in _moves(engine, aid)
