"""The offers of the LinkedIn search the extension notifies the candidate of, and « Postuler »,
which accepts one (#1434). In the real app on a real database; only the models are mocked."""

import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from chrome_reading import EXTENSION, Chrome, get_application
from code_filling import URL, code_fill_client, overlapping_calls
from code_filling import engine as engine  # fixture
from copilot_tab_asks import northwind_offer
from fastapi.testclient import TestClient
from linkedin_fakes import TRIAGED
from review_decisions import decide_offer, reviewed_offer
from scan_setup import Clock
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.models import Application, Label, Offer
from applai.offers.triage import retriage_offer
from applai.orchestrator import ENDED_STATES, ApplicationState
from applai.profile import load_profile
from applai.settings import SettingsError, notification_min_score

FOUND = datetime(2026, 11, 1, 8, 30, tzinfo=UTC)  # when reviewed_offer's offers were added
NOTIFICATIONS = "/api/browser/notifications"
LIMIT = "- company: Pivoine Analytics\n  max: 1\n  days: 90\n"


@pytest.fixture
def app_clock() -> Clock:
    return Clock(FOUND + timedelta(hours=1))


def _found(engine: Engine, slug: str = "ai-engineer", state: str = "triaged", **offer: Any) -> int:
    """An offer the LinkedIn search found an hour ago, triaged at 60 unless told otherwise."""
    found: dict[str, Any] = {"score": 60, "source": "search_linkedin"} | offer
    return reviewed_offer(engine, slug, state, **found)


def _listed(client: TestClient) -> list[dict[str, Any]]:
    answer = client.get(NOTIFICATIONS, headers=EXTENSION)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _ids(client: TestClient) -> list[int]:
    return [offer["id"] for offer in _listed(client)]


def _shown(client: TestClient, *offer_ids: int) -> None:
    body = {"offer_ids": offer_ids}
    assert client.post(f"{NOTIFICATIONS}/shown", json=body, headers=EXTENSION).status_code == 204


def _accept(client: TestClient, offer_id: int) -> Any:
    return client.post(f"{NOTIFICATIONS}/{offer_id}/accept", headers=EXTENSION)


def _stored(data_dir: Path) -> list[str]:
    """Every row of the database."""
    with closing(sqlite3.connect(data_dir / "applai.db")) as database:
        return list(database.iterdump())


def _recorded(engine: Engine, offer_id: int) -> tuple[list[int], list[tuple[str, bool]]]:
    """The offer's applications, and its labels' decisions with whether each is a correction."""
    with Session(engine) as session:
        of_offer = select(Application.id).where(Application.offer_id == offer_id)
        labels = session.scalars(select(Label).where(Label.offer_id == offer_id))
        return list(session.scalars(of_offer)), [(x.decision, x.correction) for x in labels]


def _close(engine: Engine, client: TestClient, offer_id: int) -> None:
    """The extension finds the offer's page taken down by LinkedIn."""
    with Session(engine) as session, session.begin():
        offer = session.get_one(Offer, offer_id)
        offer.url = f"https://www.linkedin.com/jobs/view/41000000{offer_id:02}"
    page = f"/api/browser/pages/{offer_id}/failure"
    assert client.post(page, json={"status": 404}, headers=EXTENSION).status_code == 204


def _sent_at_pivoine(engine: Engine) -> None:
    sent = reviewed_offer(engine, "data-analyst", "accepted")
    with Session(engine) as session, session.begin():
        at = FOUND.replace(tzinfo=None)
        session.add(Application(user_id=1, offer_id=sent, state="sent", created_at=at))


def test_the_search_s_offers_at_60_or_more_are_listed_best_score_first(
    engine: Engine, client: TestClient
):
    least = _found(engine)
    best = _found(engine, "llm-engineer", score=82)

    offer = {"company": "Pivoine Analytics", "earlier_application": None}
    offer |= {"started_application": None}
    assert _listed(client) == [
        {"id": best, "title": "Llm engineer", "score": 82} | offer,
        {"id": least, "title": "Ai engineer", "score": 60} | offer,
    ]


def test_a_listed_offer_says_the_earlier_application_to_review_s_card_shows(
    engine: Engine, client: TestClient
):
    _found(engine)
    _sent_at_pivoine(engine)

    [card] = client.get("/api/review", params={"view": "to_review"}).json()

    [listed] = _listed(client)
    assert listed["earlier_application"] == card["earlier_application"]
    assert listed["earlier_application"]["title"] == "Data analyst"


@pytest.mark.parametrize(
    "other",
    [
        {"score": 59},
        {"source": "alert_linkedin"},
        {"source": None},
        {"state": "screened_out", "rule": "contract"},
        {"user_id": 2},
    ],
    ids=["one-point-under", "another-source", "no-source", "set-aside", "another-candidate"],
)
def test_another_offer_is_not_listed(engine: Engine, client: TestClient, other: dict[str, Any]):
    _found(engine, **other)

    assert _listed(client) == []


@pytest.mark.parametrize("decision", ["interested", "not_interested", "later"])
def test_an_offer_decided_on_is_not_listed(engine: Engine, client: TestClient, decision: str):
    offer_id = _found(engine)
    assert _ids(client) == [offer_id]

    reasons = {"reasons": ["mission"]} if decision == "not_interested" else {}
    assert decide_offer(client, offer_id, decision, **reasons).status_code == 201

    assert _listed(client) == []


def test_an_offer_the_site_closed_is_not_listed(engine: Engine, client: TestClient):
    offer_id = _found(engine)
    assert _ids(client) == [offer_id]

    _close(engine, client, offer_id)

    assert _listed(client) == []


def test_an_offer_12_hours_old_is_not_listed(engine: Engine, client: TestClient, app_clock: Clock):
    offer_id = _found(engine)
    app_clock.now = FOUND + timedelta(hours=12, seconds=-1)
    assert _ids(client) == [offer_id]

    app_clock.now = FOUND + timedelta(hours=12)

    assert _listed(client) == []


def test_the_score_is_a_setting_and_an_offer_out_of_to_review_is_never_listed(
    engine: Engine, client: TestClient, tmp_path: Path
):
    offer_id = _found(engine, score=55)
    settings = tmp_path / "settings.yaml"
    extension = settings.read_text()
    settings.write_text(f"{extension}notification_min_score: 50\n")
    assert _ids(client) == [offer_id]

    settings.write_text(f"{extension}notification_min_score: 50\nreview_min_score: 56\n")

    assert _listed(client) == []


@pytest.mark.parametrize("bad", ["high", "101", "-1", "60.5", "true"])
def test_the_score_defaults_to_60_and_a_bad_value_is_refused_and_named(
    engine: Engine, client: TestClient, tmp_path: Path, bad: str
):
    assert notification_min_score(tmp_path) == 60
    offer_id = _found(engine)
    settings = tmp_path / "settings.yaml"
    extension = settings.read_text()
    settings.write_text(f"{extension}notification_min_score: {bad}\n")

    with pytest.raises(SettingsError, match="notification_min_score must be a whole number"):
        notification_min_score(tmp_path)
    refused = client.get(NOTIFICATIONS, headers=EXTENSION)

    assert (refused.status_code, "notification_min_score" in refused.text) == (500, True)
    settings.write_text(extension)
    assert _ids(client) == [offer_id]  # not lost: listed once the setting is right


def test_an_offer_shown_is_not_listed_again_after_a_restart_and_another_still_is(
    engine: Engine, client: TestClient, tmp_path: Path, app_clock: Clock
):
    shown, other = _found(engine), _found(engine, "llm-engineer")

    _shown(client, shown)

    assert _ids(client) == [other]
    again = create_app(tmp_path, frontend_dir=tmp_path / "none", clock=app_clock)
    with TestClient(again, base_url="http://127.0.0.1") as restarted:
        assert _ids(restarted) == [other]


def test_shown_twice_or_with_an_unknown_id_changes_nothing_else(
    engine: Engine, client: TestClient, tmp_path: Path, app_clock: Clock
):
    offer_id = _found(engine)
    with Session(engine) as session:
        updated_at = session.get_one(Offer, offer_id).updated_at
    _shown(client, offer_id)
    before = _stored(tmp_path)

    app_clock.now += timedelta(minutes=1)
    _shown(client, offer_id)
    _shown(client, offer_id, 999)
    _shown(client)

    assert _stored(tmp_path) == before
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).updated_at == updated_at  # a quota may count by it


def test_an_offer_shown_then_triaged_again_is_not_listed_again(
    engine: Engine, client: TestClient, tmp_path: Path
):
    offer_id, unseen = _found(engine), _found(engine, "llm-engineer", score=30)
    _shown(client, offer_id)

    runner, profile = AgentRunner(FakeBackend([TRIAGED] * 2)), load_profile(tmp_path)
    for each in (offer_id, unseen):  # as a page read again or applai retriage does, at 78
        retriage_offer(runner, engine, each, "Python et SQL.", profile)

    assert _ids(client) == [unseen]


def test_postuler_does_what_interested_does_and_sends_nothing(tmp_path: Path, engine: Engine):
    offer_id = northwind_offer(engine)

    with code_fill_client(tmp_path, Chrome()) as client:
        accepted = _accept(client, offer_id)
        asked = client.get("/api/browser/code-fills", headers=EXTENSION).json()
        sends = client.get("/api/browser/sends", headers=EXTENSION).json()

    [application_id], labels = _recorded(engine, offer_id)
    assert (accepted.status_code, accepted.json()) == (
        200,
        {"application_id": application_id, "offer_url": URL},  # the page to open at once
    )
    assert labels == [("interested", False)]
    form = {"application_id": application_id, "url": URL}  # its form's, looked for
    assert asked == [form | {"front": False, "tab_id": None}]
    application = get_application(engine, application_id)
    assert (application.state, application.fast_apply_at) == ("created", None)
    assert (application.send_authorized_at, sends) == (None, [])


def test_accepting_an_offer_set_aside_is_a_correction(engine: Engine, client: TestClient):
    offer_id = _found(engine, score=30)

    assert _accept(client, offer_id).status_code == 200

    assert _recorded(engine, offer_id)[1] == [("interested", True)]


def test_accepted_twice_or_after_interested_gives_the_same_application(
    engine: Engine, client: TestClient, tmp_path: Path
):
    offer_id, decided = _found(engine), _found(engine, "llm-engineer")
    (tmp_path / "company_limits.yaml").write_text(LIMIT.replace("max: 1", "max: 2"))
    assert decide_offer(client, decided, "interested").status_code == 201

    answers = [_accept(client, each) for each in (offer_id, offer_id, decided)]  # no place is left

    [first], labels = _recorded(engine, offer_id)
    [second], labels_of_decided = _recorded(engine, decided)
    assert [answer.json()["application_id"] for answer in answers] == [first, first, second]
    assert labels == labels_of_decided == [("interested", False)]


def test_two_overlapping_accepts_give_one_application(engine: Engine, client: TestClient):
    offer_id = _found(engine)

    answers = overlapping_calls(client, *[lambda: _accept(client, offer_id)] * 2)

    [application_id], labels = _recorded(engine, offer_id)
    assert [answer.json()["application_id"] for answer in answers] == [application_id] * 2
    assert labels == [("interested", False)]


def test_an_accept_overlapping_interested_gives_one_application_and_one_label(
    engine: Engine, client: TestClient
):
    offer_id = _found(engine)

    accepted, decided = overlapping_calls(
        client,
        lambda: _accept(client, offer_id),
        lambda: decide_offer(client, offer_id, "interested"),
    )

    [application_id], labels = _recorded(engine, offer_id)
    assert accepted.json()["application_id"] == application_id
    assert decided.status_code in (201, 409)  # 409: the accept came first
    assert labels == [("interested", False)]


def _refused(client: TestClient, data_dir: Path, offer_id: int) -> tuple[int, str]:
    """The refusal's status and code, the same at a retry, nothing being recorded."""
    before = _stored(data_dir)
    first, second = _accept(client, offer_id), _accept(client, offer_id)
    assert (first.status_code, first.text) == (second.status_code, second.text)
    assert _stored(data_dir) == before
    return first.status_code, first.json()["detail"]


def test_no_place_left_is_refused(engine: Engine, client: TestClient, tmp_path: Path):
    offer_id = _found(engine)
    _sent_at_pivoine(engine)
    (tmp_path / "company_limits.yaml").write_text(LIMIT)

    assert _refused(client, tmp_path, offer_id) == (409, "company_full")


def test_a_declined_offer_is_refused(engine: Engine, client: TestClient, tmp_path: Path):
    offer_id = _found(engine)
    decide_offer(client, offer_id, "not_interested", reasons=["mission"])

    assert _refused(client, tmp_path, offer_id) == (409, "offer_declined")


def test_a_closed_offer_is_refused(engine: Engine, client: TestClient, tmp_path: Path):
    offer_id = _found(engine)
    _close(engine, client, offer_id)

    assert _refused(client, tmp_path, offer_id) == (409, "offer_closed")


def test_an_unknown_offer_is_refused(engine: Engine, client: TestClient, tmp_path: Path):
    other_candidate = _found(engine, user_id=2)

    assert _refused(client, tmp_path, 999) == (404, "offer_unknown")
    assert _refused(client, tmp_path, other_candidate) == (404, "offer_unknown")


def test_an_invalid_quota_file_refuses_and_is_named_then_a_retry_accepts(
    engine: Engine, client: TestClient, tmp_path: Path
):
    offer_id, limits = _found(engine), tmp_path / "company_limits.yaml"
    limits.write_text(LIMIT.replace("max: 1", "max: 0"))

    status, detail = _refused(client, tmp_path, offer_id)

    assert (status, "company_limits.yaml" in detail) == (500, True)
    limits.write_text(LIMIT)
    assert _accept(client, offer_id).status_code == 200


def test_the_demo_lists_and_accepts_nothing(engine: Engine, tmp_path: Path, app_clock: Clock):
    offer_id = _found(engine)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", clock=app_clock, demo=True)

    with TestClient(app, base_url="http://127.0.0.1") as demo:
        assert _listed(demo) == []
        assert _refused(demo, tmp_path, offer_id) == (403, "demo")


@pytest.mark.parametrize(
    "origin", ["http://127.0.0.1", "https://evil.example", "chrome-extension://" + "a" * 32]
)
def test_any_other_origin_than_the_extension_s_is_refused(
    engine: Engine, client: TestClient, tmp_path: Path, origin: str
):
    offer_id, headers = _found(engine), {"Origin": origin}
    before = _stored(tmp_path)

    refused = [
        client.get(NOTIFICATIONS, headers=headers),
        client.post(f"{NOTIFICATIONS}/shown", json={"offer_ids": [offer_id]}, headers=headers),
        client.post(f"{NOTIFICATIONS}/{offer_id}/accept", headers=headers),
    ]

    assert [answer.status_code for answer in refused] == [403] * 3
    assert _stored(tmp_path) == before


STARTED = "Data engineer (stage 6 mois, Lyon)"
BEFORE_SENT = [state for state in ApplicationState if state not in ENDED_STATES]


def _application(
    engine: Engine,
    title: str = STARTED,
    state: str = "created",
    company: str = "Pivoine Analytics",
    **application: Any,
) -> int:
    """An application on the offer the candidate added under another link."""
    offer_id = reviewed_offer(engine, "started", "accepted", title=title)
    with Session(engine) as session, session.begin():
        session.get_one(Offer, offer_id).company = company
        added = Application(user_id=1, offer_id=offer_id, state=state, **application)
        session.add(added)
        session.flush()
        return added.id


def _started(client: TestClient) -> str | None:
    [listed] = _listed(client)
    return listed["started_application"]


@pytest.mark.parametrize("by_hand_at", [None, FOUND], ids=["applai", "by-hand"])
@pytest.mark.parametrize("state", BEFORE_SENT)
def test_an_application_not_sent_under_another_link_is_said(
    engine: Engine, client: TestClient, state: str, by_hand_at: datetime | None
):
    _found(engine, title="Data engineer F/H")
    _application(engine, state=state, by_hand_at=by_hand_at)

    [listed] = _listed(client)

    assert (listed["started_application"], listed["earlier_application"]) == (STARTED, None)


@pytest.mark.parametrize(
    ("title", "company"),
    [
        ("DATA ENGINEER H/F", "Pivoine Analytics"),
        ("Data\u00a0enginéer\n(H/F)", "Pivoine Analytics SAS"),
    ],
    ids=["case-and-gender-mark", "accent-space-line-break-legal-suffix"],
)
def test_the_same_title_written_another_way_is_said(
    engine: Engine, client: TestClient, title: str, company: str
):
    _found(engine, title="Data engineer F/H")
    _application(engine, title, company=company)

    assert _started(client) == title


@pytest.mark.parametrize(
    "other",
    [
        {"state": "dropped"},
        {"state": "refused"},
        {"title": "Senior data engineer"},
        {"title": "Data analyst"},
        {"company": "Brightlake"},
        {"company": "Groupe Pivoine"},
    ],
    ids=["dropped", "refused", "longer-title", "other-title", "other-company", "generic-word"],
)
def test_another_application_is_not_said_as_started(
    engine: Engine, client: TestClient, other: dict[str, str]
):
    _found(engine, title="Data engineer F/H")
    _application(engine, **other)

    assert _started(client) is None


def test_an_offer_accepted_with_no_application_is_not_said(engine: Engine, client: TestClient):
    _found(engine, title="Data engineer F/H")
    reviewed_offer(engine, "started", "accepted", title=STARTED)

    assert _started(client) is None


@pytest.mark.parametrize(
    ("title", "company"),
    [("(H/F)", "Pivoine Analytics"), ("Data engineer", "SAS")],
    ids=["title", "company"],
)
def test_a_company_or_a_title_that_folds_to_nothing_matches_nothing(
    engine: Engine, client: TestClient, title: str, company: str
):
    offer_id = _found(engine, title=title)
    with Session(engine) as session, session.begin():
        session.get_one(Offer, offer_id).company = company
    _application(engine, title, company=company)

    assert _started(client) is None


@pytest.mark.parametrize(
    ("action", "body"), [("sent-outside", None), ("drop", {"reasons": ["mission"]})]
)
def test_an_application_sent_or_dropped_between_two_rounds_is_no_longer_said(
    engine: Engine, client: TestClient, action: str, body: dict[str, Any] | None
):
    _found(engine, title="Data engineer F/H")
    application_id = _application(engine)
    assert _started(client) == STARTED

    url = f"/api/applications/{application_id}"
    assert client.post(f"{url}/{action}", json=body).status_code == 204

    assert _started(client) is None
    if action == "drop":  # « Repêcher »: started again
        assert client.post(f"{url}/rescue").status_code == 204
        assert _started(client) == STARTED


def test_postuler_on_an_offer_started_under_another_link_creates_its_application(
    engine: Engine, client: TestClient
):
    offer_id = _found(engine, title="Data engineer F/H")
    started = _application(engine)
    assert _started(client) == STARTED

    answer = _accept(client, offer_id)

    [application_id], _ = _recorded(engine, offer_id)
    assert (answer.status_code, answer.json()["application_id"]) == (200, application_id)
    assert application_id != started


def test_the_decision_route_stays_closed_to_the_extension(
    engine: Engine, client: TestClient, tmp_path: Path
):
    offer_id = _found(engine)
    before, url = _stored(tmp_path), f"/api/offers/{offer_id}/decision"

    refused = client.post(url, json={"decision": "interested"}, headers=EXTENSION)

    assert (refused.status_code, _stored(tmp_path)) == (403, before)
