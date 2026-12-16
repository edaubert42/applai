"""Copilot's start (ADR 0014): the extension sends the offer the candidate has open, applAI finds
or creates it, refuses a duplicate or a full quota, accepts it for the candidate and starts form
capture and Drafting. In the real app on a real database; the models are mocked."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from test_filling_cv import _sources  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_form_reader import Chrome, _app, _read  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.agents import AgentError, FailureKind
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Label, Offer, Scan, StateChange
from applai.orchestrator import Actor, move
from applai.texts.drafting import AGENT as DRAFTING
from applai.texts.form_reader import AGENT as FORM_READER

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
URL = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer"  # its own form
POSTING: dict[str, Any] = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Pivoine Analytics aide les bibliothèques à prêter mieux.</p>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics"},
}
PAGE = (
    f'<html><head><script type="application/ld+json">{json.dumps(POSTING)}</script></head>'
    "<body><main><p>Pivoine Analytics aide les bibliothèques à prêter mieux.</p></main></body>"
    "</html>"
)
NO_COMPANY = "<html><head><title>Data engineer</title></head><body><p>Missions</p></body></html>"
WHY: dict[str, Any] = {
    "label": "Pourquoi nous ?", "type": "textarea", "required": True, "options": []}  # fmt: skip
FAILED = AgentError("form_reader", FailureKind.TIMEOUT)


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():  # today's scan is done: none at startup
        now = datetime.now(UTC).replace(tzinfo=None)
        session.add(Scan(user_id=1, by_hand=False, started_at=now, finished_at=now, errors=[]))
    yield engine
    engine.dispose()


def _copilot(client: TestClient, url: str = URL, html: str = PAGE, **choices: Any) -> Any:
    body = {"url": url, "html": html, "tab_id": 812, "language": "fr", "photo": "auto"} | choices
    return client.post("/api/browser/copilot", json=body, headers=EXTENSION)


def _client(tmp_path: Path, backend: Chrome) -> TestClient:
    return TestClient(_app(tmp_path, backend, clock=lambda: NOON), base_url="http://127.0.0.1")


def _offer(engine: Engine, url: str, state: str, application: str | None = None,
           **values: Any) -> int:  # fmt: skip
    """An offer of the fictional Pivoine Analytics in state, with its application in one."""
    with Session(engine) as session, session.begin():
        values = {"title": "Data engineer", "company": "Pivoine Analytics", **values}
        offer = Offer(user_id=1, url=url, state=state, **values)
        session.add(offer)
        session.flush()
        if application is not None:
            session.add(Application(user_id=1, offer_id=offer.id, state=application))
        return offer.id


def _count(engine: Engine, model: type[Offer] | type[Application] | type[Label]) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def _application(engine: Engine, offer_id: int | None = None) -> Application:
    with Session(engine) as session:
        query = select(Application)
        if offer_id is not None:
            query = query.where(Application.offer_id == offer_id)
        return session.scalars(query).one()


def _agents(backend: Chrome) -> list[str]:
    return [spec.name for spec in backend.specs]


def test_an_unknown_url_becomes_a_manual_offer_read_from_the_page_and_accepted_by_the_candidate(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(_read(WHY))

    with _client(tmp_path, backend) as client:
        started = _copilot(client, language="en", photo="without")

    assert started.status_code == 202
    with Session(engine) as session:
        offer = session.scalars(select(Offer)).one()
        application = session.scalars(select(Application)).one()
        [label] = session.scalars(select(Label)).all()
        moves = session.execute(
            select(StateChange.from_state, StateChange.to_state, StateChange.actor)
            .where(StateChange.application_id.is_(None))
            .order_by(StateChange.id)
        ).all()
    assert started.json() == {"offer_id": offer.id, "application_id": application.id}
    assert (offer.url, offer.origin, offer.title, offer.company, offer.state) == (
        URL, "manual", "Data engineer", "Pivoine Analytics", "accepted")  # fmt: skip
    assert "bibliothèques" in (offer.description or "")
    assert [tuple(m) for m in moves] == [("new", "described", "watch"),
                                         ("described", "accepted", "candidate")]  # fmt: skip
    assert (label.level, label.decision, label.offer_id) == ("offer", "interested", offer.id)
    assert _agents(backend) == [FORM_READER]  # no triage; Drafting fails: no profile
    assert (application.copilot_at, application.copilot_tab_id) == (NOON.replace(tzinfo=None), 812)
    assert (application.copilot_language, application.copilot_photo) == ("en", "without")
    # Form capture as after a decision: its URL found, then read in the candidate's tab.
    [sent] = [json.loads(spec.input) for spec in backend.specs]
    assert (sent["form_url"], sent["offer_url"], sent["tab_id"]) == (URL, URL, 812)
    assert (application.form_url, application.state) == (URL, "form_captured")


@pytest.mark.parametrize("html", [NO_COMPANY, "<html><body></body></html>"])
def test_a_page_with_no_company_answers_404_no_offer_in_french_and_creates_nothing(
    tmp_path: Path, engine: Engine, html: str
):
    with _client(tmp_path, Chrome()) as client:
        refused = _copilot(client, html=html)
        again = _copilot(client, html=html)

    assert (refused.status_code, again.status_code) == (404, 404)
    assert "ni offre ni entreprise" in refused.json()["detail"]
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [0, 0, 0]


LINKEDIN = "https://www.linkedin.com/jobs/view/4012345678/"


@pytest.mark.parametrize(
    ("earlier", "clicked", "origin", "status", "sent"),
    [
        (URL, URL.replace("jobs.lever", "JOBS.LEVER") + "#apply", "applai", None, "sent"),
        (LINKEDIN, "https://www.linkedin.com/jobs/view/data-engineer-4012345678/?trk=x",
         "applai", None, "sent"),
        (URL, URL, "applai", None, "refused"),  # sent, then the company said no (#796)
        (URL, URL, "old_workflow", "Candidature envoyée", None),  # a Notion row
        (URL, URL, "old_workflow", "Refus", None),  # a refused Notion row
    ],
)  # fmt: skip
def test_the_same_offer_already_sent_answers_409_naming_the_earlier_application(
    tmp_path: Path, engine: Engine, earlier: str, clicked: str, origin: str,
    status: str | None, sent: str | None,
):  # fmt: skip
    offer_id = _offer(engine, earlier, "accepted" if sent else "new", sent,
                      origin=origin, notion_status=status)  # fmt: skip
    before = [_count(engine, model) for model in (Offer, Application, Label)]

    with _client(tmp_path, Chrome()) as client:
        refused = _copilot(client, url=clicked)

    application_id = _application(engine).id if sent else None
    assert refused.status_code == 409
    assert refused.json()["detail"] == {"duplicate": {
        "offer_id": offer_id, "application_id": application_id, "title": "Data engineer",
        "company": "Pivoine Analytics"}}  # fmt: skip
    assert [_count(engine, model) for model in (Offer, Application, Label)] == before


ANALYST = "https://jobs.lever.co/pivoine-analytics/77-analyst"  # another offer: another title


def test_another_offer_of_the_same_company_already_sent_is_allowed(tmp_path: Path, engine: Engine):
    _offer(engine, ANALYST, "accepted", "sent", title="Data analyst")

    with _client(tmp_path, Chrome(FAILED)) as client:
        started = _copilot(client)

    assert started.status_code == 202
    assert _count(engine, Application) == 2


def test_a_full_quota_answers_409_as_the_decision_does_and_creates_nothing(
    tmp_path: Path, engine: Engine
):
    (tmp_path / "company_limits.yaml").write_text(
        "- company: Pivoine Analytics\n  max: 1\n  days: 90\n"
    )
    _offer(engine, ANALYST, "accepted", "validated", title="Data analyst")
    triaged = _offer(engine, ANALYST.replace("77", "78"), "later", title="Data analyst")
    before = [_count(engine, model) for model in (Offer, Application, Label)]

    with _client(tmp_path, Chrome()) as client:
        refused = _copilot(client)
        decided = client.post(f"/api/offers/{triaged}/decision", json={"decision": "interested"})

    assert (refused.status_code, decided.status_code) == (409, 409)
    assert refused.json()["detail"] == decided.json()["detail"]
    assert refused.json()["detail"]["used"] == 1
    assert [_count(engine, model) for model in (Offer, Application, Label)] == before


def test_a_to_do_old_workflow_offer_without_a_description_is_read_from_the_page_then_accepted(
    tmp_path: Path, engine: Engine
):
    offer_id = _offer(engine, URL, "new", origin="old_workflow", notion_status="A postuler ASAP")

    with _client(tmp_path, Chrome(FAILED)) as client:
        started = _copilot(client)

    assert started.status_code == 202
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        moves = session.execute(
            select(StateChange.from_state, StateChange.to_state, StateChange.actor)
            .where(StateChange.application_id.is_(None))
            .order_by(StateChange.id)
        ).all()
    assert (offer.origin, offer.state) == ("old_workflow", "accepted")
    assert "bibliothèques" in (offer.description or "")
    assert [tuple(m) for m in moves] == [("new", "described", "watch"),
                                         ("described", "accepted", "candidate")]  # fmt: skip
    assert _application(engine, offer_id).copilot_at == NOON.replace(tzinfo=None)
    assert _count(engine, Offer) == 1


def test_a_page_with_no_text_refuses_the_click_on_an_old_workflow_offer_and_accepts_nothing(
    tmp_path: Path, engine: Engine
):
    offer_id = _offer(engine, URL, "new", origin="old_workflow", notion_status="A postuler ASAP")
    empty = "<html><body></body></html>"

    with _client(tmp_path, Chrome(FAILED)) as client:
        refused = _copilot(client, html=empty)
        again = _copilot(client, html=empty)
        assert (_count(engine, Application), _count(engine, Label)) == (0, 0)
        retried = _copilot(client)  # a retry on a readable page still works

    assert (refused.status_code, again.status_code) == (422, 422)
    assert "n'a pas pu lire" in refused.json()["detail"]
    assert retried.status_code == 202
    assert (_count(engine, Application), _count(engine, Label)) == (1, 1)
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "accepted"


def test_a_declined_offer_is_accepted_again_by_a_new_label(tmp_path: Path, engine: Engine):
    offer_id = _offer(engine, URL, "declined")

    with _client(tmp_path, Chrome(FAILED)) as client:
        started = _copilot(client)

    assert started.status_code == 202
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).state == "accepted"
        assert [label.decision for label in session.scalars(select(Label))] == ["interested"]
    assert _application(engine, offer_id).copilot_at == NOON.replace(tzinfo=None)


def test_a_dropped_application_answers_409_with_its_date_and_nothing_moves(
    tmp_path: Path, engine: Engine
):
    offer_id = _offer(engine, URL, "accepted", "created")
    with Session(engine) as session, session.begin():
        application = session.scalars(select(Application)).one()
        move(session, application, "dropped", Actor.CANDIDATE)
        session.scalars(select(StateChange)).one().changed_at = datetime(2026, 11, 3, 9, 0)

    with _client(tmp_path, Chrome()) as client:
        refused = _copilot(client)

    assert (refused.status_code, refused.json()["detail"]) == (
        409, "Candidature abandonnée le 03/11/2026.")  # fmt: skip
    application = _application(engine, offer_id)
    assert (application.state, application.copilot_at) == ("dropped", None)
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [1, 1, 0]


@pytest.mark.parametrize("state", ["created", "filled", "validated"])
def test_an_application_in_progress_is_taken_over_never_duplicated_nor_moved(
    tmp_path: Path, engine: Engine, state: str
):
    offer_id = _offer(engine, URL, "accepted", state)
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        started = _copilot(client)

    application = _application(engine, offer_id)
    assert started.status_code == 202
    assert started.json() == {"offer_id": offer_id, "application_id": application.id}
    assert (application.state, application.copilot_at) == (state, NOON.replace(tzinfo=None))
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [1, 1, 0]
    assert backend.specs == []  # no reading nor drafting started again


@pytest.mark.parametrize(
    ("state", "plan", "filled"),
    [("answers_checked", None, None), ("filled", [], 0),
     ("filled", [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "value": "Lyon"}], 2)],
)  # fmt: skip
def test_the_status_counts_the_actions_of_the_fill_plan_null_before_it_is_planned(
    tmp_path: Path, engine: Engine, state: str, plan: list[dict[str, Any]] | None,
    filled: int | None,
):  # fmt: skip
    write_profile_without_cv_sources(tmp_path)  # the status looks for the CV's file
    offer_id = _offer(engine, URL, "accepted", state)
    with Session(engine) as session, session.begin():
        session.scalars(select(Application)).one().fill_plan = plan

    with _client(tmp_path, Chrome()) as client:
        status = client.get("/api/browser/copilot", params={"url": URL}, headers=EXTENSION)

    assert status.status_code == 200
    assert (status.json()["offer_id"], status.json()["filled"]) == (offer_id, filled)


def test_another_language_on_an_application_in_progress_is_refused_and_changes_nothing(
    tmp_path: Path, engine: Engine
):
    offer_id = _offer(engine, URL, "accepted", "filled")
    with _client(tmp_path, Chrome()) as client:
        first = _copilot(client, language="fr", photo="without")
        second = _copilot(client, language="en", photo="auto")
        retry = _copilot(client, language="fr", photo="without")

    application = _application(engine, offer_id)
    assert (first.status_code, retry.status_code) == (202, 202)
    assert second.status_code == 409
    assert (application.copilot_language, application.copilot_photo) == ("fr", "without")
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [1, 1, 0]


def test_a_click_keeps_the_language_an_application_taken_over_was_drafted_in(
    tmp_path: Path, engine: Engine
):
    drafted = _offer(engine, URL, "accepted", "drafted")  # no copilot language: drafted in fr
    created = _offer(engine, f"{URL}-2", "accepted", "created")  # nothing drafted yet
    with _client(tmp_path, Chrome()) as client:
        other = _copilot(client, language="en")
        same = _copilot(client, language="fr", photo="without")
        chosen = _copilot(client, url=f"{URL}-2", language="en")

    assert (other.status_code, same.status_code, chosen.status_code) == (409, 202, 202)
    assert "en français" in other.json()["detail"]
    application = _application(engine, drafted)
    assert (application.copilot_language, application.copilot_photo) == ("fr", "without")
    assert _application(engine, created).copilot_language == "en"
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [2, 2, 0]


def test_a_failed_form_reading_is_recorded_and_a_new_call_reads_again_once_under_its_lock(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(FAILED, _read(WHY))
    app = _app(tmp_path, backend, clock=lambda: NOON)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        first = _copilot(client)
        failed = _application(engine)
        with app.state.watch.runner.lock(FORM_READER, application_id=failed.id):
            held = _copilot(client)
        held_error = _application(engine).form_agent_error
        again = _copilot(client)

    assert (first.status_code, failed.state, failed.form_agent_error) == (
        202, "created", "form_agent_timeout")  # fmt: skip
    assert held.status_code == 409
    assert held_error == "form_agent_timeout"  # nothing cleared while the reader runs
    assert again.status_code == 202
    assert _agents(backend) == [FORM_READER, FORM_READER]  # Drafting fails: no profile
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [1, 1, 1]
    assert _application(engine).state == "form_captured"


def test_a_failed_drafting_is_recorded_and_a_new_call_drafts_again_under_its_lock(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(_read(WHY), AgentError(DRAFTING, FailureKind.TIMEOUT))
    app = _app(tmp_path, backend, clock=lambda: NOON)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        _copilot(client)  # read, then Drafting fails: there is no profile yet
        failed = _application(engine)
        write_profile_without_cv_sources(tmp_path)
        with app.state.watch.runner.lock(DRAFTING, application_id=failed.id):
            held = _copilot(client)
        again = _copilot(client)

    assert (failed.state, failed.draft_error is not None) == ("form_captured", True)
    assert held.status_code == 409
    assert again.status_code == 202
    assert _agents(backend) == [FORM_READER, DRAFTING]  # read once, drafted again once
    application = _application(engine)
    assert (application.state, application.draft_error) == (
        "form_captured", "agent drafting failed: timeout")  # fmt: skip
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [1, 1, 1]


def test_the_demo_refuses_the_route_and_a_web_page_cannot_reach_it(tmp_path: Path, engine: Engine):
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend", demo=True)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        demo = _copilot(client)
        body = {"url": URL, "html": PAGE, "tab_id": 1, "language": "fr", "photo": "auto"}
        page = client.post("/api/browser/copilot", json=body,
                           headers={"Origin": "http://127.0.0.1"})  # fmt: skip

    assert (demo.status_code, page.status_code) == (403, 403)
    assert "demo" in demo.json()["detail"]
    assert "extension" in page.json()["detail"]
    assert _count(engine, Offer) == 0


def test_two_rows_of_one_offer_without_the_exact_url_take_over_the_one_with_an_application(
    tmp_path: Path, engine: Engine
):
    _offer(engine, "https://www.linkedin.com/jobs/view/3999000111", "new")
    started_id = _offer(engine, "https://fr.linkedin.com/jobs/view/data-engineer-3999000111",
                        "accepted", "filled")  # fmt: skip
    backend = Chrome()

    with _client(tmp_path, backend) as client:
        started = _copilot(client, "https://www.linkedin.com/jobs/view/3999000111/?trk=x")

    application = _application(engine, started_id)
    assert started.status_code == 202
    assert started.json() == {"offer_id": started_id, "application_id": application.id}
    assert (application.state, application.copilot_at) == ("filled", NOON.replace(tzinfo=None))
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [2, 1, 0]


@pytest.mark.parametrize(("state", "status"), [("filled", 202), ("dropped", 409)])
def test_a_variant_row_with_an_application_wins_over_the_exact_url_row_without_one(
    tmp_path: Path, engine: Engine, state: str, status: int
):
    exact = "https://www.linkedin.com/jobs/view/3999000111/"
    _offer(engine, exact, "new")
    started_id = _offer(engine, "https://fr.linkedin.com/jobs/view/data-engineer-3999000111",
                        "accepted", state)  # fmt: skip

    with _client(tmp_path, Chrome()) as client:
        answer = _copilot(client, exact)

    application = _application(engine, started_id)
    assert answer.status_code == status
    copilot_at = NOON.replace(tzinfo=None) if status == 202 else None
    assert (application.state, application.copilot_at) == (state, copilot_at)
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [2, 1, 0]


def _status_with_cv(tmp_path: Path, engine: Engine, plan: list[dict[str, Any]] | None,
                    rendered: bool) -> dict[str, Any]:  # fmt: skip
    """The status of an application with this fill plan, its CV rendered or not, and the bytes
    each of its files' url serves."""
    write_profile_without_cv_sources(tmp_path)
    _offer(engine, URL, "accepted", "filled")
    application = _application(engine)
    with Session(engine) as session, session.begin():
        session.get_one(Application, application.id).fill_plan = plan
    if rendered:
        _sources(tmp_path, "fr", "en")  # the profile renders its CVs: cv.pdf is the one rendered
        folder = tmp_path / "applications" / str(application.id)
        folder.mkdir(parents=True)
        (folder / "cv.pdf").write_bytes(b"%PDF-1.7 rendered for the offer")
    with _client(tmp_path, Chrome()) as client:
        status = client.get("/api/browser/copilot", params={"url": URL}, headers=EXTENSION).json()
        status["served"] = [client.get(f["url"]).content for f in status["files"]]
    return status


def test_a_cv_the_plan_does_not_attach_is_listed_not_attached_and_served(
    tmp_path: Path, engine: Engine
):
    status = _status_with_cv(tmp_path, engine, [{"field": 0, "value": "Jeanne"}], rendered=True)

    assert [(f["slot"], f["attached"]) for f in status["files"]] == [("cv", False)]
    assert status["served"] == [b"%PDF-1.7 rendered for the offer"]


def test_a_cv_the_plan_attaches_is_listed_once_attached(tmp_path: Path, engine: Engine):
    plan = [{"field": 3, "kind": "attach", "value": "cv"}]
    status = _status_with_cv(tmp_path, engine, plan, rendered=True)

    assert [(f["slot"], f["attached"]) for f in status["files"]] == [("cv", True)]
    assert status["served"] == [b"%PDF-1.7 rendered for the offer"]


@pytest.mark.parametrize("plan", [None, []])
def test_no_cv_rendered_and_no_plan_lists_no_file(
    tmp_path: Path, engine: Engine, plan: list[dict[str, Any]] | None
):
    status = _status_with_cv(tmp_path, engine, plan, rendered=False)

    assert status["files"] == []
