"""Fast apply sends nothing when a person of the company is already in touch with the candidate, or
when that was not checked (#1552, ADR 0012): the real app, SQLite and migrations, against a fake
Graph and models.

Paths of the result a check hands the form gate: the agent's fill, Retry, the supervisor's schedule
and the demo's fill; a Review that failed then its retry; two Reviews that overlap; fast apply
turned off, a takeover and a form read again during the check; applAI stopped during it; the
candidate's own final validation after a stop. Out of reach: the code's fill, always a copilot
application's, and by hand, which no Review runs on."""

import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from chrome_filling import TAB, ask_for_fills, fill_client, opens_its_tab, validate_and_authorize
from chrome_reading import Chrome, wait_until
from chrome_reading import engine as engine  # fixture
from fake_microsoft import NOW, FakeMicrosoft, Mail, mailbox_watch
from fake_microsoft import microsoft as microsoft  # fixture
from fast_apply_forms import (
    CLEAN,
    FIELDS,
    FILLED,
    PLAN,
    application_of,
    fast_applying,
    moves,
    result,
)
from fastapi.testclient import TestClient
from pivoine_filling import EXTENSION
from pivoine_filling import data_dir as data_dir  # fixture
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind
from applai.app import create_app
from applai.control import supervisor
from applai.demo import demo_fill
from applai.models import AgentRun, Application, Offer
from applai.orchestrator import Actor, move

QUOTE = "Seriez-vous disponible jeudi pour un appel ?"
CALL = Mail(
    "call",
    "camille@brightlake.example",
    NOW - timedelta(days=2),
    f"Bonjour, {QUOTE} Camille, Brightlake",
    "Votre profil",
    "Camille Martin",
)
SAID = {"contact": True, "sure": True, "mail": 1, "person": "Camille Martin", "quote": QUOTE}
FOUND, POSSIBLE = result(SAID), result(SAID | {"sure": False})
NOBODY = result(SAID | {"contact": False, "mail": None, "quote": ""})
KEPT = {"sure": True, "person": "Camille Martin", "on": "2026-11-12", "quote": QUOTE}
DOWN = AgentError("review", FailureKind.TIMEOUT)
EARLIER = datetime(2026, 11, 20, 10, 0)  # an earlier check's end
STAGES = {
    "form_captured": Actor.FORM_CAPTURE,
    "drafted": Actor.DRAFTING,
    "answers_checked": Actor.FAST_APPLY,
    "filled": Actor.FILLING,
}
GATE_PASSED = [
    ("filled", "reviewed", "review"),
    ("reviewed", "form_checked", "fast_apply"),
    ("form_checked", "validated", "fast_apply"),
]


class Models(Chrome):
    """The models' answers in order; meanwhile[agent], once, happens during the agent's run."""

    def __init__(self, *results: AgentResult | Exception, during: Any = None) -> None:
        super().__init__(*results, during=during)
        self.meanwhile = dict[str, Callable[[], object]]()
        self.told_to_end = threading.Event()

    def run(self, spec: AgentSpec) -> AgentResult:
        self.meanwhile.pop(spec.name, lambda: None)()
        return super().run(spec)

    def stop(self, spec: AgentSpec) -> None:
        self.told_to_end.set()

    @property
    def ran(self) -> list[str]:
        return [spec.name for spec in self.specs]


def _filled(engine: Engine, state: str = "filled", **values: Any) -> int:
    """A clean fast-apply application of the fictional Brightlake, filled."""
    stored: dict[str, Any] = {"form_fields": FIELDS, "filled_fields": FILLED, "fill_plan": PLAN}
    return fast_applying(engine, state, "Brightlake", **stored | {"fill_count": 1} | values)


def _review(client: TestClient, application_id: int) -> int:
    """« Réessayer » on the Review: it runs to its end before the answer is back."""
    return client.post(f"/api/applications/{application_id}/review").status_code


def _sends(client: TestClient) -> list[int]:
    sends = client.get("/api/browser/sends", headers=EXTENSION).json()
    return [send["application_id"] for send in sends]


def _stopped(client: TestClient, engine: Engine, application_id: int) -> str | None:
    """Why fast apply stopped, as the board says, on an application reviewed and not to send."""
    application = application_of(engine, application_id)
    assert (application.state, application.send_authorized_at) == ("reviewed", None)
    assert (application.review_problems, application.review_error) == ([], None)
    assert _sends(client) == []
    waiting = client.get("/api/applications").json()["waiting"]
    return next(row["fast_apply_stopped"] for row in waiting if row["id"] == application_id)


def _set(engine: Engine, application_id: int, **values: Any) -> None:
    with Session(engine) as session, session.begin():
        for name, value in values.items():
            setattr(session.get_one(Application, application_id), name, value)


@pytest.mark.parametrize("mails", [[], [CALL]], ids=["no mail", "a mail that is no contact"])
def test_with_no_contact_a_clean_application_is_validated_and_its_send_authorized(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, mails: list[Mail]
):
    microsoft.mails += mails
    models = Models(*[NOBODY for _ in mails], CLEAN)
    application_id = _filled(engine)
    with fill_client(data_dir, models, microsoft=microsoft) as client:
        assert _review(client, application_id) == 202
        assert _sends(client) == [application_id]
    assert moves(engine, application_id) == GATE_PASSED
    assert application_of(engine, application_id).fast_apply_stopped is None
    assert models.ran == [*["company_contact" for _ in mails], "review"]


@pytest.mark.parametrize("answer", [FOUND, POSSIBLE], ids=["found", "possible"])
def test_a_contact_stops_fast_apply_and_the_candidates_own_validation_then_sends(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, answer: AgentResult
):
    microsoft.mails.append(CALL)
    application_id = _filled(engine)
    with fill_client(data_dir, Models(answer, CLEAN), microsoft=microsoft) as client:
        _review(client, application_id)
        assert _stopped(client, engine, application_id) == "company_contact"
        assert validate_and_authorize(client, application_id).status_code == 204
        assert _sends(client) == [application_id]


FAILURES: dict[str, Any] = {
    "not set up": None,
    "expired": None,
    "graph": 500,
    "network": httpx2.ConnectError("no network"),
    "agent": AgentError("company_contact", FailureKind.TIMEOUT),
    "too many mails": NOBODY,
    "no company": None,
    "unexpected": RuntimeError("nobody expected it"),
}


@pytest.mark.parametrize("before", ["never checked", "none", "contact"])
@pytest.mark.parametrize("failure", FAILURES)
def test_a_check_that_fails_stops_fast_apply_whatever_an_earlier_one_found(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, failure: str, before: str
):
    what = FAILURES[failure]
    microsoft.mails.append(CALL)
    microsoft.revoked = failure == "expired"
    if failure in ("graph", "network", "unexpected"):
        microsoft.search_failures.append(what)
    if failure == "too many mails":
        microsoft.mails = [
            Mail(f"{n}", CALL.sender, NOW - timedelta(hours=n), "Brightlake") for n in range(1, 22)
        ]
    agent = [what] if failure in ("agent", "too many mails") else []
    checked_at = None if before == "never checked" else EARLIER
    kept = KEPT if before == "contact" else None
    application_id = _filled(engine, company_contact=kept, company_contact_checked_at=checked_at)
    if failure == "no company":
        with Session(engine) as session, session.begin():
            session.scalars(select(Offer)).one().company = ""
    signed_in = None if failure == "not set up" else microsoft

    models = Models(*agent, CLEAN)
    with fill_client(data_dir, models, microsoft=signed_in) as client:
        _review(client, application_id)
        code = "company_contact" if before == "contact" else "contact_not_checked"
        assert _stopped(client, engine, application_id) == code
        supervisor.tick(
            engine,
            data_dir,
            cast(Any, client.app).state.watch.runner,
            lambda: datetime.now(UTC) + timedelta(hours=1),
        )
        assert models.ran == [*["company_contact" for _ in agent], "review"]  # nothing retried
        assert validate_and_authorize(client, application_id).status_code == 204
        assert _sends(client) == [application_id]


def _by_the_form_filler(data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, _: Any) -> int:
    read_at = datetime.now(UTC).replace(tzinfo=None)
    aid = _filled(engine, "answers_checked", filled_fields=None, read_in_chrome_at=read_at)
    fields = [{"value": None, "file": None, "unfilled": None, **field} for field in FILLED]
    filled = result({"fields": fields, "error": None, "unread_fields": []})
    models = Models(filled, FOUND, CLEAN, during=opens_its_tab(engine))
    with fill_client(data_dir, models, microsoft=microsoft) as client:
        ask_for_fills(client)
    return aid


def _by_the_supervisor(data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, patch: Any) -> int:
    """The app's own schedule retries a Review that failed."""
    patch.setattr(supervisor, "EVERY_S", 0.05)
    aid = _filled(engine, review_error=str(DOWN), updated_at=EARLIER)
    with fill_client(data_dir, Models(FOUND, CLEAN), microsoft=microsoft):
        wait_until(lambda: application_of(engine, aid).state != "filled")
    return aid


def _by_the_demo(data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, patch: Any) -> int:
    typed: list[dict[str, Any]] = [*FILLED[:6]]
    states = [{**f, "file": f["file"][0]} if "file" in f else f for f in typed]
    (data_dir / "recorded.json").write_text(json.dumps(states))
    (data_dir / "recorded.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    patch.setattr(demo_fill, "FILLS", data_dir)

    def key(_: demo_fill.Plan) -> str:
        return "recorded"

    patch.setattr(demo_fill, "fill_key", key)
    aid = _filled(engine, "answers_checked", form_fields=FIELDS[:6], filled_fields=None)
    watch = mailbox_watch(data_dir, AgentRunner(Models(FOUND, CLEAN)), microsoft)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, demo=True)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert client.post(f"/api/applications/{aid}/fill").status_code == 202
    return aid


@pytest.mark.parametrize("start", [_by_the_form_filler, _by_the_supervisor, _by_the_demo])
def test_each_other_start_of_a_review_checks_the_mailbox(
    data_dir: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    monkeypatch: pytest.MonkeyPatch,
    start: Callable[..., int],
):
    microsoft.mails.append(CALL)
    application = application_of(engine, start(data_dir, engine, microsoft, monkeypatch))
    assert (application.state, application.send_authorized_at) == ("reviewed", None)
    assert (application.fast_apply_stopped, len(microsoft.searches)) == ("company_contact", 1)


NOT_RUNNING: dict[str, tuple[dict[str, Any], int]] = {
    "off": ({"fast_apply_at": None}, 202),
    "stopped": ({"fast_apply_stopped": "judge_warning"}, 202),
    "copilot": ({"copilot_at": EARLIER, "review_error": str(DOWN)}, 202),
    "by hand": ({"by_hand_at": EARLIER}, 409),
}


@pytest.mark.parametrize("why", NOT_RUNNING)
def test_a_review_of_an_application_fast_apply_does_not_run_on_checks_nothing(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, why: str
):
    values, status = NOT_RUNNING[why]
    microsoft.mails.append(CALL)
    application_id = _filled(engine)
    _set(engine, application_id, company_contact_checked_at=EARLIER, **values)
    models = Models(CLEAN)
    with fill_client(data_dir, models, microsoft=microsoft) as client:
        assert _review(client, application_id) == status
        assert (_sends(client), microsoft.searches) == ([], [])
    assert models.ran == (["review"] if status == 202 else [])
    application = application_of(engine, application_id)
    assert application.company_contact_checked_at == EARLIER
    assert application.fast_apply_stopped == values.get("fast_apply_stopped")


@pytest.mark.parametrize(("first", "last"), [(NOBODY, FOUND), (FOUND, NOBODY)])
def test_a_review_that_failed_checks_again_at_its_retry_and_only_the_last_result_counts(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, first: Any, last: Any
):
    microsoft.mails.append(CALL)
    application_id = _filled(engine)
    models = Models(first, DOWN, last, CLEAN)
    with fill_client(data_dir, models, microsoft=microsoft) as client:
        _review(client, application_id)
        failed = application_of(engine, application_id)
        assert (failed.state, failed.review_error) == ("filled", str(DOWN))
        assert (failed.fast_apply_stopped, _sends(client)) == (None, [])
        _review(client, application_id)
        if last is FOUND:
            assert _stopped(client, engine, application_id) == "company_contact"
        else:
            assert _sends(client) == [application_id]
    assert models.ran == ["company_contact", "review"] * 2


@pytest.mark.parametrize("ends_first", ["the one that checks", "the other"])
def test_of_two_reviews_that_overlap_the_one_whose_check_did_not_start_authorizes_nothing(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft, ends_first: str
):
    microsoft.mails.append(CALL)
    application_id = _filled(engine)
    models = Models(NOBODY, CLEAN, CLEAN)
    reviewing, over = threading.Event(), threading.Event()
    with (
        fill_client(data_dir, models, microsoft=microsoft) as client,
        ThreadPoolExecutor(1) as pool,
    ):

        def other() -> None:  # during the first one's check
            second = pool.submit(_review, client, application_id)
            if ends_first == "the other":
                assert second.result(20) == 202
            else:
                assert reviewing.wait(20)

        def held() -> None:  # the second one's Review, until the first ended
            reviewing.set()
            assert ends_first == "the other" or over.wait(20)

        models.meanwhile |= {"company_contact": other, "review": held}
        _review(client, application_id)
        over.set()
        pool.shutdown()
        if ends_first == "the other":
            assert _stopped(client, engine, application_id) == "contact_not_checked"
        else:
            assert _sends(client) == [application_id]
            assert moves(engine, application_id) == GATE_PASSED  # once, by the first
    assert models.ran.count("company_contact") == 1


def test_fast_apply_turned_off_during_the_check_stays_off_and_authorizes_nothing(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.mails.append(CALL)
    application_id = _filled(engine)
    models = Models(NOBODY, CLEAN)
    with fill_client(data_dir, models, microsoft=microsoft) as client:
        off = f"/api/applications/{application_id}/fast-apply"
        models.meanwhile["company_contact"] = lambda: client.delete(off).raise_for_status()
        _review(client, application_id)
        assert _stopped(client, engine, application_id) is None
    assert application_of(engine, application_id).fast_apply_at is None


def test_the_check_waits_for_the_review_so_a_mail_that_comes_after_the_accept_stops_it(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft
):
    with Session(engine) as session, session.begin():
        url = "https://jobs.example.org/brightlake/7"
        offer = Offer(id=7, user_id=1, url=url, title="Data engineer", company="Brightlake")
        offer.state = "triaged"
        session.add(offer)
    with fill_client(data_dir, Models(FOUND, CLEAN), microsoft=microsoft) as client:
        accepted = client.post("/api/offers/7/decision", json={"decision": "fast_apply"})
        assert (accepted.is_success, microsoft.searches) == (True, [])
        microsoft.mails.append(CALL)
        with Session(engine) as session, session.begin():  # filled since, as its stages do
            application = session.scalars(select(Application)).one()
            application_id, application.form_url_error = application.id, None
            application.form_fields, application.filled_fields = FIELDS, FILLED
            application.fill_plan = PLAN
            for state, actor in STAGES.items():
                move(session, application, state, actor)
        _review(client, application_id)
        assert _stopped(client, engine, application_id) == "company_contact"


def test_a_takeover_during_the_check_ends_it_and_nothing_is_reviewed_nor_sent(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.mails.append(CALL)
    application_id = _filled(engine, lock_tab=TAB, lock_set_at=EARLIER)
    models = Models(NOBODY, NOBODY)  # the check ended, then the one of the takeover
    checking = threading.Event()
    with (
        fill_client(data_dir, models, microsoft=microsoft) as client,
        ThreadPoolExecutor(1) as pool,
    ):

        def held() -> None:
            checking.set()
            assert models.told_to_end.wait(20)

        models.meanwhile["company_contact"] = held
        started = pool.submit(_review, client, application_id)
        assert checking.wait(20)
        taken = client.post(
            f"/api/browser/copilot/{application_id}/take-over",
            json={"tab_id": TAB},
            headers=EXTENSION,
        )
        assert (taken.status_code, started.result(20)) == (204, 202)
        assert _sends(client) == []
        wait_until(lambda: len(models.specs) == 2)
    application = application_of(engine, application_id)
    assert (application.state, application.send_authorized_at) == ("filled", None)
    assert (application.fast_apply_stopped, models.ran.count("review")) == ("taken_over", 0)
    assert application.review_error == "review_stopped"


def test_the_form_is_not_read_again_during_the_check_as_its_review_may_send(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.mails.append(CALL)
    application_id = _filled(engine)
    models, answers = Models(NOBODY, CLEAN), list[int]()
    with fill_client(data_dir, models, microsoft=microsoft) as client:
        again = f"/api/applications/{application_id}/read-again"
        models.meanwhile["company_contact"] = lambda: answers.append(client.post(again).status_code)
        _review(client, application_id)
        assert (answers, _sends(client)) == ([409], [application_id])


def test_applai_stopped_during_the_check_sends_nothing_and_the_retry_checks_again(
    data_dir: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.mails.append(CALL)
    application_id = _filled(engine)
    with Session(engine) as session, session.begin():  # as a stopped process leaves its run
        offer_id = session.get_one(Application, application_id).offer_id
        session.add(
            AgentRun(
                user_id=1,
                offer_id=offer_id,
                application_id=application_id,
                agent="company_contact",
                model="claude-haiku-5-5",
                started_at=EARLIER,
                duration_ms=0,
                outcome="running",
            )
        )
    with fill_client(data_dir, Models(FOUND, CLEAN), microsoft=microsoft) as client:
        cut = application_of(engine, application_id)
        assert (cut.state, cut.review_error) == ("filled", "interrupted_review")
        assert (_sends(client), microsoft.searches) == ([], [])
        assert _review(client, application_id) == 202
        assert _stopped(client, engine, application_id) == "company_contact"
    with Session(engine) as session:
        assert session.scalar(select(func.count(AgentRun.id))) == 3
