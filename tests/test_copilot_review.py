"""Copilot: Review runs on the filled form and warns, the send stays the candidate's click
(ADR 0016). Real SQLite, migrations and app; the models are mocked, the hook is real."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from test_copilot_gate import (  # type: ignore[import-not-found]
    DRAFTED,
    _agents,  # pyright: ignore[reportPrivateUsage]
    _drafted,  # pyright: ignore[reportPrivateUsage]
)
from test_fast_apply_gates import (  # type: ignore[import-not-found]
    CLEAN,
    FILLED,
    SUPPORTED,
    _client,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _moves,  # pyright: ignore[reportPrivateUsage]
    _result,  # pyright: ignore[reportPrivateUsage]
)
from test_filling import EXTENSION
from test_filling import data_dir as data_dir  # fixture
from test_filling import engine as engine  # fixture
from test_form_filler import ADDRESS, opens_its_tab  # type: ignore[import-not-found]
from test_form_reader import Chrome  # type: ignore[import-not-found]

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind
from applai.form import form_filler
from applai.models import Application, Offer
from applai.pipeline.review import review_in_background


def _problems(*found: tuple[str, str, str]) -> AgentResult:
    return _result({"problems": [{"severity": s, "field": f, "message": m} for s, f, m in found]})


BLOCKING = _problems(("blocking", "Prénom", "Le prénom ne correspond pas au profil."))
OLDER = _problems(("warning", "Prénom", "Relecture du premier remplissage."))
NEWER = _problems(("warning", "Prénom", "Relecture du second remplissage."))


class WhileReviewing(Chrome):
    """Chrome's models; then runs as Review's first run starts, before its answer."""

    def __init__(self, *results: AgentResult | Exception, during: Any,
                 then: Callable[[], None] | None) -> None:  # fmt: skip
        super().__init__(*results, during=during)
        self.then = then

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "review" and self.then is not None:
            then, self.then = self.then, None
            then()
        return super().run(spec)


def _fill(
    engine: Engine, data_dir: Path, application_id: int, *reviews: AgentResult | Exception,
    then: Callable[[], None] | None = None,
) -> WhileReviewing:  # fmt: skip
    """The form_filler fills the copilot tab, as test_form_filler.filled_in_chrome, then Review
    answers reviews; then runs while the first Review runs."""
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        application.read_in_chrome_at = datetime.now(UTC).replace(tzinfo=None)
    every = [*FILLED, {"field": 7, "value": "Un poste en CDI."}]  # the missing answer, by hand
    complete = [{"value": None, "file": None, "unfilled": None, **f} for f in every]
    filled = _result({"fields": complete, "error": None, "unread_fields": []})
    backend = WhileReviewing(filled, *reviews, during=opens_its_tab(engine), then=then)
    runner = AgentRunner(backend)
    form_filler.fill_in_chrome(engine, data_dir, runner, application_id, ADDRESS,
                               runner.lock(form_filler.AGENT, application_id=application_id),
                               lambda: datetime.now(UTC), review_in_background)  # fmt: skip
    return backend


def _url(engine: Engine, application_id: int) -> str:
    with Session(engine) as session:
        return session.get_one(Offer, _get(engine, application_id).offer_id).url


def _send_mode(client: TestClient, application_id: int) -> str | None:
    """What the extension's lock lets through in the tab (GET /api/browser/locks)."""
    locks = client.get("/api/browser/locks", headers=EXTENSION).json()
    return next(lock for lock in locks if lock["application_id"] == application_id).get("send")


def _sent_reasons(client: TestClient, application_id: int) -> list[str]:
    steps = client.get(f"/api/applications/{application_id}/trace").json()["steps"]
    return next(s for s in steps if s["kind"] == "gate" and s["to_state"] == "sent")["reasons"]


def test_after_a_copilot_fill_review_runs_on_its_own_and_its_problems_are_stored(
    data_dir: Path, engine: Engine
):
    application_id = _drafted(engine, data_dir, DRAFTED, SUPPORTED)

    backend = _fill(engine, data_dir, application_id, BLOCKING)

    application = _get(engine, application_id)
    assert (application.state, application.review_error) == ("filled", None)
    assert application.review_problems == BLOCKING.output["problems"]
    assert _agents(engine, application_id)[-1] == "review"
    sent = json.loads(next(s for s in backend.specs if s.name == "review").input)
    assert {"offer", "checked_answers", "filled_fields", "attachments"} <= set(sent)
    assert [f["value"] for f in sent["filled_fields"]][:1] == ["Jeanne"]


@pytest.mark.parametrize(
    ("review", "while_reviewing", "reasons"),
    [(BLOCKING, True, ["review_running"]), (BLOCKING, False, ["review_blocking"]),
     (CLEAN, False, [])],
)  # fmt: skip
def test_the_candidates_send_goes_through_while_review_runs_or_blocks_and_the_trace_says_so(
    data_dir: Path, engine: Engine, review: AgentResult, while_reviewing: bool,
    reasons: list[str],
):  # fmt: skip
    application_id = _drafted(engine, data_dir, DRAFTED, SUPPORTED)
    seen: list[tuple[str | None, int]] = []
    with _client(data_dir) as client:

        def send() -> None:
            mode = _send_mode(client, application_id)
            seen.append((mode, client.post(f"/api/browser/copilot/{application_id}/sent",
                                           headers=EXTENSION).status_code))  # fmt: skip

        _fill(engine, data_dir, application_id, review, then=send if while_reviewing else None)
        if not while_reviewing:
            send()
        said = _sent_reasons(client, application_id)

    assert seen == [("candidate", 204)]  # the lock let the send through, at once
    application = _get(engine, application_id)
    assert application.state == "sent"
    assert _moves(engine, application_id)[-1] == ("filled", "sent", "candidate")
    assert application.review_problems == review.output["problems"]  # stored after the send too
    assert said == reasons


@pytest.mark.parametrize("review", [CLEAN, BLOCKING])
def test_a_send_unconfirmed_while_review_ran_keeps_its_note_when_confirmed_after_review(
    data_dir: Path, engine: Engine, review: AgentResult
):
    application_id = _drafted(engine, data_dir, DRAFTED, SUPPORTED)
    with _client(data_dir) as client:

        def unconfirmed() -> None:
            url = f"/api/browser/copilot/{application_id}/unconfirmed"
            assert client.post(url, headers=EXTENSION).status_code == 204

        _fill(engine, data_dir, application_id, review, then=unconfirmed)
        assert _get(engine, application_id).state == "filled"  # Review has ended
        url = f"/api/browser/copilot/{application_id}/sent-by-hand"
        assert client.post(url, headers=EXTENSION).status_code == 204
        said = _sent_reasons(client, application_id)

    assert said == ["review_running"]
    assert _get(engine, application_id).state == "sent"


def test_a_failed_review_shows_in_the_window_the_send_stays_open_and_a_retry_reviews_once(
    data_dir: Path, engine: Engine
):
    application_id = _drafted(engine, data_dir, DRAFTED, SUPPORTED)
    _fill(engine, data_dir, application_id, AgentError("review", FailureKind.TIMEOUT))
    failed = _get(engine, application_id)

    with _client(data_dir, CLEAN) as client:
        status = client.get("/api/browser/copilot", params={"url": _url(engine, application_id)},
                            headers=EXTENSION).json()  # fmt: skip
        mode = _send_mode(client, application_id)
        retry = f"/api/browser/copilot/{application_id}/review"
        answers = [client.post(retry, headers=EXTENSION).status_code for _ in range(2)]

    assert (failed.state, failed.review_error, failed.review_problems) == (
        "filled", "agent review failed: timeout", None)  # fmt: skip
    assert (status["review"], status["problems"]) == ("failed", [])
    assert mode == "candidate"
    assert answers == [202, 409]
    assert _agents(engine, application_id).count("review") == 2  # the failed one, one retry
    application = _get(engine, application_id)
    assert (application.state, application.review_error, application.review_problems) == (
        "filled", None, [])  # fmt: skip


def test_two_overlapping_fills_of_the_tab_never_leave_the_older_fills_review(
    data_dir: Path, engine: Engine
):
    application_id = _drafted(engine, data_dir, DRAFTED, SUPPORTED)
    with _client(data_dir) as client:

        def fill_again() -> None:  # the same fields, while the first fill's Review runs
            again = client.post(f"/api/applications/{application_id}/fill-again")
            assert again.status_code == 204, again.text
            _fill(engine, data_dir, application_id, NEWER)

        _fill(engine, data_dir, application_id, OLDER, then=fill_again)

    application = _get(engine, application_id)
    assert application.review_problems == NEWER.output["problems"]
    assert (application.state, application.review_error) == ("filled", None)
    assert _agents(engine, application_id).count("review") == 2
