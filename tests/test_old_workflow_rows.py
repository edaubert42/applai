"""The old workflow's offers on the Applications board (#1609): each in the group its Notion status
says, and none beside the applAI application it stands for."""

from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from fake_notion import NOTION_YAML
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import Application, Offer, OfferOrigin, StateChange

pytestmark = pytest.mark.usefixtures("machine_in_paris")

COMPANY, TITLE = "Brindille Logistique", "Ingénieur IA"
SENT, REFUSED, INTERVIEW, EXCHANGE = "Candidature envoyée", "Non retenue", "Entretien", "Échange"
CONFIG = (
    f"{NOTION_YAML}refused_status: {REFUSED}\ninterview_status: {INTERVIEW}\n"
    f"exchange_status: {EXCHANGE}\nkeep_statuses: [Test technique, {INTERVIEW}]\n"
    "archived_statuses: [Abandonnée]\n"
)
SENT_AT, DAY = datetime(2026, 12, 15, 10), date(2026, 12, 15)
NOTED = datetime(2026, 12, 18, 12)


@pytest.fixture(autouse=True)
def config(data_dir: Path) -> Path:
    path = data_dir / "notion.yaml"
    path.write_text(CONFIG)
    return path


def _notion_row(
    engine: Engine,
    status: str | None = SENT,
    *,
    title: str = TITLE,
    company: str = COMPANY,
    sent_on: date | None = DAY,
) -> None:
    """An offer of the old workflow, as the sync keeps it."""
    with Session(engine) as session, session.begin():
        url = f"https://jobs.example.org/notion/{company}/{title}/{status}"
        session.add(
            Offer(
                user_id=1,
                url=url,
                title=title,
                company=company,
                notion_status=status,
                origin=OfferOrigin.OLD_WORKFLOW,
                notion_sent_on=sent_on,
            )
        )


def _application(
    engine: Engine,
    state: str = "sent",
    *,
    title: str = TITLE,
    sent_at: datetime | None = SENT_AT,
    **facts: datetime,
) -> int:
    """An application of applAI in state, sent at sent_at (UTC) unless None."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url="https://careers.example.org/12",
            title=title,
            company=COMPANY,
            state="accepted",
        )
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, **facts)
        session.add(application)
        session.flush()
        if sent_at is not None:
            session.add(
                StateChange(
                    user_id=1,
                    offer_id=offer.id,
                    application_id=application.id,
                    from_state="validated",
                    to_state="sent",
                    actor="candidate",
                    changed_at=sent_at,
                )
            )
        return application.id


def _listed(client: TestClient) -> list[tuple[str, bool]]:
    """Each row of the board, sorted: its group, and whether it is an application of applAI."""
    response = client.get("/api/applications")
    assert response.status_code == 200
    board: dict[str, list[dict[str, Any]]] = response.json()
    rows = [(group, row["id"] is not None) for group, rows in board.items() for row in rows]
    return sorted(rows)


@pytest.mark.parametrize(
    ("status", "groups"),
    [
        (SENT, ["sent"]),
        (REFUSED, ["refused"]),
        (INTERVIEW, ["interviews"]),  # a keep status too: what it means is known
        (EXCHANGE, ["exchanges"]),
        ("Test technique", ["sent"]),  # a keep status applAI cannot read: nothing guessed
        (None, ["archived"]),
        ("A postuler ASAP", []),
        ("Abandonnée", []),
        ("Refus", []),  # the default name, which this notion.yaml replaces
    ],
)
def test_an_old_workflow_row_is_in_the_group_of_its_notion_status(
    engine: Engine, client: TestClient, status: str | None, groups: list[str]
):
    _notion_row(engine, status)

    assert _listed(client) == [(group, False) for group in groups]


def test_the_row_keeps_its_status_as_written_and_the_day_it_was_sent(
    engine: Engine, client: TestClient
):
    _notion_row(engine, REFUSED)

    [row] = client.get("/api/applications").json()["refused"]

    assert (row["state"], row["changed_at"]) == (REFUSED, "2026-12-15T12:00:00Z")
    assert row["sent_at"] is None  # the strip leaves it out


@pytest.mark.parametrize("content", [None, "database_id: [\n"], ids=["no file", "not YAML"])
def test_without_a_readable_notion_yaml_the_default_statuses_have_their_group(
    engine: Engine, client: TestClient, config: Path, content: str | None
):
    config.unlink() if content is None else config.write_text(content)
    _notion_row(engine, SENT)
    _notion_row(engine, "Refus")

    assert _listed(client) == [("refused", False), ("sent", False)]


@pytest.mark.parametrize(
    ("status", "state", "facts", "group"),
    [
        (SENT, "sent", {}, "sent"),
        (SENT, "sent", {"exchange_at": NOTED}, "exchanges"),
        (SENT, "sent", {"interview_at": NOTED}, "interviews"),
        (SENT, "sent", {"archived_at": NOTED}, "archived"),
        (SENT, "refused", {}, "refused"),
        (None, "sent", {}, "sent"),
        (EXCHANGE, "sent", {"interview_at": NOTED}, "interviews"),  # an interview says more
        (EXCHANGE, "refused", {"exchange_at": NOTED}, "refused"),
        (INTERVIEW, "refused", {"interview_at": NOTED}, "refused"),
        (INTERVIEW, "sent", {"interview_at": NOTED, "archived_at": NOTED}, "archived"),
        (REFUSED, "refused", {}, "refused"),
    ],
)
def test_a_job_sent_by_applai_shows_once_whatever_was_recorded_on_it(
    engine: Engine,
    client: TestClient,
    status: str | None,
    state: str,
    facts: dict[str, Any],
    group: str,
):
    _application(engine, state, **facts)
    _notion_row(engine, status)

    assert _listed(client) == [(group, True)]


@pytest.mark.parametrize(
    ("title", "company", "sent_at"),
    [
        ("INGENIEUR IA (H/F) (temps plein, hybride)", COMPANY, SENT_AT),
        (TITLE, "Cabinet Casoar (client : Brindille Logistique SAS)", SENT_AT),
        (TITLE, COMPANY, datetime(2026, 12, 14, 23, 30)),  # the 15th at 00:30 in Paris
    ],
    ids=["title written otherwise", "through an agency", "sent after midnight in Paris"],
)
def test_the_same_send_is_found_however_notion_writes_it(
    engine: Engine, client: TestClient, title: str, company: str, sent_at: datetime
):
    _application(engine, sent_at=sent_at)
    _notion_row(engine, title=title, company=company)

    assert _listed(client) == [("sent", True)]


@pytest.mark.parametrize(
    "row",
    [
        {"sent_on": date(2026, 12, 16)},
        {"sent_on": None},
        {"company": "Groupe Brindille"},
        {"title": "Ingénieur IA embarquée"},
        {"title": "Ingénieur"},
        {"title": "Ingénieur IA (stage)"},  # the application's is a permanent contract
    ],
    ids=["another day", "no day", "another company", "longer title", "shorter title", "contract"],
)
def test_two_jobs_that_look_alike_both_show(
    engine: Engine, client: TestClient, row: dict[str, Any]
):
    _application(engine, title="Ingénieur IA (CDI)")
    _notion_row(engine, **row)

    assert _listed(client) == [("sent", False), ("sent", True)]


def test_two_titles_with_nothing_left_to_compare_both_show(engine: Engine, client: TestClient):
    _application(engine, title="(H/F)")
    _notion_row(engine, title="(CDI)")

    assert _listed(client) == [("sent", False), ("sent", True)]


@pytest.mark.parametrize(
    ("state", "group"), [("dropped", "dropped"), ("filled", "in_progress"), ("drafted", "waiting")]
)
def test_an_application_applai_did_not_send_hides_no_send_of_the_old_workflow(
    engine: Engine, client: TestClient, state: str, group: str
):
    _application(engine, state, sent_at=None)
    _notion_row(engine)

    assert _listed(client) == sorted([(group, True), ("sent", False)])


@pytest.mark.parametrize(
    ("status", "state", "facts", "groups"),
    [
        (REFUSED, "sent", {"interview_at": NOTED}, ["interviews", "refused"]),
        (REFUSED, "sent", {"archived_at": NOTED}, ["archived", "refused"]),
        (INTERVIEW, "sent", {}, ["sent", "interviews"]),
        (INTERVIEW, "sent", {"exchange_at": NOTED}, ["exchanges", "interviews"]),
        (INTERVIEW, "sent", {"archived_at": NOTED}, ["archived", "interviews"]),
        (INTERVIEW, "refused", {}, ["refused", "interviews"]),
        (EXCHANGE, "sent", {}, ["sent", "exchanges"]),
        (EXCHANGE, "sent", {"archived_at": NOTED}, ["archived", "exchanges"]),
        (EXCHANGE, "refused", {}, ["refused", "exchanges"]),
    ],
)
def test_a_reply_the_application_does_not_have_is_not_lost(
    engine: Engine,
    client: TestClient,
    status: str,
    state: str,
    facts: dict[str, Any],
    groups: list[str],
):
    _application(engine, state, **facts)
    _notion_row(engine, status)

    ours, notions = groups
    assert _listed(client) == sorted([(ours, True), (notions, False)])


def test_a_refusal_only_notion_knows_shows_until_the_application_has_it(
    engine: Engine, client: TestClient
):
    app_id = _application(engine)
    _notion_row(engine, REFUSED)
    both = [("refused", False), ("sent", True)]
    assert _listed(client) == both

    assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204
    assert _listed(client) == [("refused", True)]

    assert client.delete(f"/api/applications/{app_id}/refusal").status_code == 204
    assert _listed(client) == both
    with Session(engine) as session:  # the board hides a row: it erases no offer
        assert len(session.scalars(select(Offer)).all()) == 2
