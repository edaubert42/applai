from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.app import create_app
from applai.database import open_database
from applai.models import AgentRun, Application, Label, Offer, StateChange, Triage
from applai.settings import DEFAULT_REVIEW_MIN_SCORE, SettingsError, review_min_score

CARD: dict[str, Any] = {
    "tags": {
        "location": {"text": "Paris 11e", "verdict": "+"},
        "work_mode": {"text": "Hybride", "verdict": "+"},
        "contract": {"text": "CDI", "verdict": "+"},
        "experience": {"text": "3 ans", "verdict": "+"},
        "salary": None,
    },
    "about": "Pivoine Analytics aide les réseaux de bibliothèques à suivre leurs prêts.",
    "mission": ["Construire les pipelines de données", "Écrire du Python et du SQL"],
    "pros": [{"text": "Data engineering au cœur du poste", "topic": "job"}],
    "cons": [{"text": "Taille de l'équipe inconnue", "verdict": "?", "topic": "job"}],
}
LOGO = "pivoine-analytics.png"


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _offer(
    engine: Engine,
    slug: str,
    state: str,
    score: int | None = None,
    rule: str | None = None,
    day: int = 1,
    user_id: int = 1,
    source: str | None = None,
    title: str | None = None,
    contract: str | None = None,
    logo: str | None = LOGO,
) -> int:
    """Store an offer of the fictional Pivoine Analytics, with a Triage card if it has a score."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id,
            url=f"https://jobs.example.org/pivoine-analytics/{slug}",
            title=title or slug.replace("-", " ").capitalize(),
            contract=contract,
            company="Pivoine Analytics",
            state=state,
            screened_rule=rule,
            logo=logo,
            source=source,
            created_at=datetime(2026, 11, day, 8, 30),
        )
        session.add(offer)
        session.flush()
        if score is not None:
            run = AgentRun(
                user_id=user_id,
                offer_id=offer.id,
                agent="triage",
                model="claude-haiku-5-5",
                started_at=datetime(2026, 11, day, 9, 0),
                duration_ms=1200,
                outcome="ok",
            )
            session.add(run)
            session.flush()
            session.add(
                Triage(user_id=user_id, offer_id=offer.id, agent_run_id=run.id, score=score, **CARD)
            )
        return offer.id


def _decide(client: TestClient, offer_id: int, decision: str, **body: Any):
    return client.post(f"/api/offers/{offer_id}/decision", json={"decision": decision, **body})


def _labels(engine: Engine) -> list[Label]:
    with Session(engine) as session:
        return list(session.scalars(select(Label).order_by(Label.id)))


def _state(engine: Engine, offer_id: int) -> str:
    with Session(engine) as session:
        return session.get_one(Offer, offer_id).state


def _titles(client: TestClient, view: str) -> list[str]:
    response = client.get("/api/review", params={"view": view})
    assert response.status_code == 200
    return [card["title"] for card in response.json()]


def test_to_review_lists_the_triaged_offers_at_the_threshold_best_first(
    engine: Engine, client: TestClient
):
    _offer(engine, "analytics-engineer", "triaged", score=55)
    _offer(engine, "data-engineer", "triaged", score=82)
    _offer(engine, "bi-developer", "triaged", score=55)
    _offer(engine, "data-analyst", "triaged", score=DEFAULT_REVIEW_MIN_SCORE)
    _offer(engine, "data-intern", "triaged", score=DEFAULT_REVIEW_MIN_SCORE - 1)
    _offer(engine, "data-steward", "later", score=90)
    _offer(engine, "other-candidate", "triaged", score=99, user_id=2)

    assert _titles(client, "to_review") == [
        "Data engineer",
        "Analytics engineer",
        "Bi developer",
        "Data analyst",
    ]


def test_a_card_without_a_logo_shows_the_one_kept_for_its_company(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "logos").mkdir()
    (tmp_path / "logos" / LOGO).write_bytes(b"\x89PNG")
    _offer(engine, "data-engineer", "triaged", score=82, logo=None)

    [card] = client.get("/api/review", params={"view": "to_review"}).json()

    assert card["logo"] == LOGO


def test_a_card_has_the_triage_result_and_the_logo(engine: Engine, client: TestClient):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82, source="alert_linkedin")

    [card] = client.get("/api/review", params={"view": "to_review"}).json()

    assert card == {
        "id": offer_id,
        "url": "https://jobs.example.org/pivoine-analytics/data-engineer",
        "title": "Data engineer",
        "company": "Pivoine Analytics",
        "logo": LOGO,
        "source": "alert_linkedin",
        "state": "triaged",
        "score": 82,
        "rule": None,
        "full_text_read": True,
        "can_reread": False,
        "rereading": False,
        "reread_error": None,
        "contract_type": None,
        "seen_at": "2026-11-01T08:30:00Z",
        "earlier_application": None,
        "quota": None,
        "glassdoor": None,
        **CARD,
    }


def test_a_card_uses_received_at_before_created_at(engine: Engine, client: TestClient):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)
    with Session(engine) as session, session.begin():
        session.get_one(Offer, offer_id).received_at = datetime(2026, 10, 29, 14, 15)

    [card] = client.get("/api/review", params={"view": "to_review"}).json()

    assert card["seen_at"] == "2026-10-29T14:15:00Z"


@pytest.mark.parametrize(
    ("title", "contract", "expected"),
    [
        ("Data engineer", "Contrat en alternance", "apprenticeship"),
        ("Stage - Data", None, "internship"),
        ("Data engineer", None, None),
        ("Stage - Data", "CDI", "permanent"),  # the offer's own contract comes before its title
        ("Data engineer", "Freelance", None),  # a contract with no name here is none
    ],
)
def test_a_card_has_the_contract_type_found_in_the_contract_then_the_title(
    engine: Engine, client: TestClient, title: str, contract: str | None, expected: str | None
):
    _offer(engine, "data-engineer", "triaged", score=82, title=title, contract=contract)

    [card] = client.get("/api/review", params={"view": "to_review"}).json()

    assert card["contract_type"] == expected


def test_each_card_of_every_view_has_its_offers_source(engine: Engine, client: TestClient):
    _offer(engine, "data-engineer", "triaged", score=82, source="alert_wttj")
    _offer(engine, "data-analyst", "later", source="alert_google")
    _offer(engine, "sales-engineer", "screened_out", rule="contract", source="alert_hellowork")
    _offer(engine, "data-steward", "triaged", score=30)

    def sources(view: str) -> list[str | None]:
        cards = client.get("/api/review", params={"view": view}).json()
        return [card["source"] for card in cards]

    assert sources("to_review") == ["alert_wttj"]
    assert sources("later") == ["alert_google"]
    assert sources("screened_out") == ["alert_hellowork", None]


def test_later_lists_the_offers_kept_for_later_newest_label_first(
    engine: Engine, client: TestClient
):
    first = _offer(engine, "data-engineer", "triaged", score=82, day=3)
    second = _offer(engine, "analytics-engineer", "triaged", score=70, day=2)
    _offer(engine, "bi-developer", "triaged", score=75)
    _decide(client, first, "later")
    _decide(client, second, "later")

    assert _titles(client, "later") == ["Analytics engineer", "Data engineer"]


def test_screened_out_lists_the_rule_screened_then_the_offers_below_the_threshold(
    engine: Engine, client: TestClient
):
    _offer(engine, "sales-engineer", "screened_out", rule="title_word:sales", day=2)
    _offer(engine, "data-trainee", "screened_out", rule="contract", day=5)
    _offer(engine, "data-analyst", "triaged", score=30)
    _offer(engine, "bi-developer", "triaged", score=35)
    _offer(engine, "data-engineer", "triaged", score=82)

    response = client.get("/api/review", params={"view": "screened_out"})

    cards = response.json()
    assert [card["title"] for card in cards] == [
        "Data trainee",
        "Sales engineer",
        "Bi developer",
        "Data analyst",
    ]
    assert [card["rule"] for card in cards] == ["contract", "title_word:sales", None, None]
    assert [card["score"] for card in cards] == [None, None, 35, 30]
    assert cards[0]["logo"] == LOGO


def test_the_threshold_is_the_review_min_score_setting_read_at_each_request(
    tmp_path: Path, engine: Engine, client: TestClient
):
    _offer(engine, "data-engineer", "triaged", score=55)
    assert _titles(client, "to_review") == ["Data engineer"]

    (tmp_path / "settings.yaml").write_text("review_min_score: 70\n")

    assert _titles(client, "to_review") == []
    assert _titles(client, "screened_out") == ["Data engineer"]


def test_review_min_score_defaults_to_40_and_a_bad_value_is_refused(tmp_path: Path):
    assert review_min_score(tmp_path) == 40
    (tmp_path / "settings.yaml").write_text("other: 1\n")
    assert review_min_score(tmp_path) == 40
    for bad in ("review_min_score: high", "review_min_score: 101", "- 1", "review_min_score: [1"):
        (tmp_path / "settings.yaml").write_text(bad)
        with pytest.raises(SettingsError, match=r"settings\.yaml"):
            review_min_score(tmp_path)


def test_an_unknown_view_is_refused(client: TestClient):
    assert client.get("/api/review", params={"view": "archived"}).status_code == 422


@pytest.mark.parametrize(("decision", "state"), [("interested", "accepted"), ("later", "later")])
def test_interested_and_later_move_the_offer_and_record_a_label(
    engine: Engine, client: TestClient, decision: str, state: str
):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)

    response = _decide(client, offer_id, decision)

    assert response.status_code == 201
    assert _state(engine, offer_id) == state
    [label] = _labels(engine)
    assert (label.user_id, label.offer_id, label.level) == (1, offer_id, "offer")
    assert (label.decision, label.reasons, label.note, label.correction) == (
        decision,
        [],
        None,
        False,
    )
    with Session(engine) as session:
        applications = session.scalars(select(Application)).all()
        assert len(applications) == (1 if decision == "interested" else 0)
        actors = session.scalars(select(StateChange.actor).where(StateChange.to_state == state))
        assert set(actors) == {"candidate"}


@pytest.mark.parametrize("body", [{}, {"reasons": []}, {"reasons": ["weather"]}, {"note": "no"}])
def test_not_interested_needs_a_reason_among_the_known_ones(
    engine: Engine, client: TestClient, body: dict[str, Any]
):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)

    assert _decide(client, offer_id, "not_interested", **body).status_code == 422

    assert _state(engine, offer_id) == "triaged"
    assert _labels(engine) == []


def test_not_interested_stores_its_reasons_and_note(engine: Engine, client: TestClient):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)

    response = _decide(
        client, offer_id, "not_interested", reasons=["salary", "location"], note="Trop loin."
    )

    assert response.status_code == 201
    assert _state(engine, offer_id) == "declined"
    [label] = _labels(engine)
    assert (label.decision, label.reasons, label.note) == (
        "not_interested",
        ["salary", "location"],
        "Trop loin.",
    )


def test_an_offer_can_be_declined_as_expired(engine: Engine, client: TestClient):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)

    assert _decide(client, offer_id, "not_interested", reasons=["expired"]).status_code == 201

    assert _state(engine, offer_id) == "declined"
    [label] = _labels(engine)
    assert label.reasons == ["expired"]


@pytest.mark.parametrize(
    ("reasons", "correction"), [(["expired"], False), (["expired", "salary"], True)]
)
def test_declining_a_proposed_offer_as_expired_only_is_not_a_correction(
    engine: Engine, client: TestClient, reasons: list[str], correction: bool
):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)

    assert _decide(client, offer_id, "not_interested", reasons=reasons).status_code == 201

    [label] = _labels(engine)
    assert label.correction is correction


def test_reasons_are_refused_on_a_decision_that_is_not_a_decline(
    engine: Engine, client: TestClient
):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)

    assert _decide(client, offer_id, "interested", reasons=["salary"]).status_code == 422
    assert _labels(engine) == []


@pytest.mark.parametrize(
    ("setup", "decision", "correction"),
    [
        # rescuing an offer the agents set aside
        (("screened_out", None, "contract"), "interested", True),
        (("triaged", 30, None), "interested", True),
        # declining an offer Triage proposed, also after "later"
        (("triaged", 82, None), "not_interested", True),
        (("later", 82, None), "not_interested", True),
        # agreeing with the agents, or keeping an offer
        (("triaged", 82, None), "interested", False),
        (("later", 82, None), "interested", False),
        (("triaged", 30, None), "not_interested", False),
        (("triaged", 82, None), "later", False),
        (("triaged", 30, None), "later", False),
    ],
)
def test_a_label_is_a_correction_when_it_goes_against_the_agents(
    engine: Engine,
    client: TestClient,
    setup: tuple[str, int | None, str | None],
    decision: str,
    correction: bool,
):
    state, score, rule = setup
    offer_id = _offer(engine, "data-engineer", state, score=score, rule=rule)
    reasons = {"reasons": ["mission"]} if decision == "not_interested" else {}

    assert _decide(client, offer_id, decision, **reasons).status_code == 201

    [label] = _labels(engine)
    assert label.correction is correction


def test_rescuing_a_screened_out_offer_accepts_it_and_creates_its_application(
    engine: Engine, client: TestClient
):
    offer_id = _offer(engine, "sales-engineer", "screened_out", rule="title_word:sales")

    assert _decide(client, offer_id, "interested").status_code == 201

    assert _state(engine, offer_id) == "accepted"
    with Session(engine) as session:
        assert session.scalars(select(Application.offer_id)).all() == [offer_id]
    assert [label.correction for label in _labels(engine)] == [True]


@pytest.mark.parametrize("second", ["interested", "later"])
def test_deciding_twice_on_an_offer_is_refused_by_the_state_machine(
    engine: Engine, client: TestClient, second: str
):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)
    assert _decide(client, offer_id, "interested").status_code == 201

    response = _decide(client, offer_id, second)

    assert response.status_code == 409
    assert _state(engine, offer_id) == "accepted"
    assert [label.decision for label in _labels(engine)] == ["interested"]
    with Session(engine) as session:
        assert len(session.scalars(select(Application)).all()) == 1


def test_a_screened_out_offer_can_only_be_rescued(engine: Engine, client: TestClient):
    offer_id = _offer(engine, "sales-engineer", "screened_out", rule="contract")

    assert _decide(client, offer_id, "later").status_code == 409
    assert _decide(client, offer_id, "not_interested", reasons=["other"]).status_code == 409

    assert _state(engine, offer_id) == "screened_out"
    assert _labels(engine) == []


def test_an_unknown_offer_or_another_candidates_offer_is_not_found(
    engine: Engine, client: TestClient
):
    other = _offer(engine, "data-engineer", "triaged", score=82, user_id=2)

    assert _decide(client, 404, "later").status_code == 404
    assert _decide(client, other, "later").status_code == 404
    assert _state(engine, other) == "triaged"


def test_screened_out_cards_of_rule_screened_offers_show_their_triage_when_they_have_one(
    engine: Engine, client: TestClient
):
    con = {"text": "CDD de moins de 6 mois", "verdict": "-"}
    with_card = _offer(engine, "data-trainee", "screened_out", rule="fixed_term", score=62, day=5)
    _offer(engine, "sales-engineer", "screened_out", rule="title_word:sales", day=2)
    with Session(engine) as session, session.begin():
        triage = session.scalars(select(Triage).where(Triage.offer_id == with_card)).one()
        triage.cons = [*CARD["cons"], con]

    cards = client.get("/api/review", params={"view": "screened_out"}).json()

    assert [card["title"] for card in cards] == ["Data trainee", "Sales engineer"]
    assert (cards[0]["score"], cards[0]["rule"], cards[0]["cons"][-1]) == (62, "fixed_term", con)
    assert (cards[1]["score"], cards[1]["rule"]) == (None, "title_word:sales")


def _already_applied(client: TestClient, offer_id: int, **body: Any):
    return _decide(client, offer_id, "not_interested", reasons=["already_applied"], **body)


def _rows(engine: Engine) -> tuple[list[Application], list[Label], list[StateChange]]:
    with Session(engine) as session:
        apps = list(session.scalars(select(Application).order_by(Application.id)))
        changes = list(session.scalars(select(StateChange).order_by(StateChange.id)))
        return apps, _labels(engine), changes


@pytest.mark.parametrize(
    ("state", "score", "rule"),
    [
        ("triaged", 82, None),  # To review
        ("later", 82, None),  # Later
        ("screened_out", None, "contract"),  # Screened out, by a rule
        ("triaged", 30, None),  # Screened out, below the threshold
    ],
)
def test_an_offer_declined_as_already_applied_ends_with_its_application_sent(
    engine: Engine, client: TestClient, state: str, score: int | None, rule: str | None
):
    offer_id = _offer(engine, "data-engineer", state, score=score, rule=rule)

    response = _already_applied(client, offer_id, note="Postulé sur leur site.")

    assert response.status_code == 201
    assert _state(engine, offer_id) == "accepted"
    [application], [offer_label, sent_label], changes = _rows(engine)
    assert application.state == "sent"
    assert [(c.application_id, c.from_state, c.to_state, c.actor) for c in changes] == [
        (None, state, "accepted", "candidate"),
        (application.id, None, "created", "candidate"),
        (application.id, "created", "sent", "candidate"),
    ]
    assert (offer_label.level, offer_label.decision, offer_label.reasons) == (
        "offer", "not_interested", ["already_applied"],
    )  # fmt: skip
    assert (offer_label.note, offer_label.correction) == ("Postulé sur leur site.", False)
    assert (sent_label.application_id, sent_label.decision, sent_label.reasons) == (
        application.id, "sent", ["outside_applai"],
    )  # fmt: skip
    assert sent_label.correction is False
    board = client.get("/api/applications").json()
    assert [row["id"] for row in board["sent"]] == [application.id]
    assert all(_titles(client, view) == [] for view in ("to_review", "later", "screened_out"))


def test_already_applied_on_an_accepted_offer_answers_409_and_writes_nothing(
    engine: Engine, client: TestClient
):  # a declined offer is accepted again by the candidate's decision (#608)
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)
    assert _decide(client, offer_id, "interested").status_code == 201
    apps, labels, changes = _rows(engine)

    assert _already_applied(client, offer_id).status_code == 409
    assert _already_applied(client, offer_id).status_code == 409

    again, labels_again, changes_again = _rows(engine)
    assert [a.state for a in again] == [a.state for a in apps] == ["created"] * len(apps)
    assert (len(labels_again), len(changes_again)) == (len(labels), len(changes))
    assert _state(engine, offer_id) == "accepted"


def test_a_failed_step_of_an_already_applied_save_writes_nothing_and_a_retry_works(
    tmp_path: Path, engine: Engine
):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)
    with engine.begin() as connection:  # the last write of the save fails, as a full disk would
        connection.exec_driver_sql(
            "CREATE TRIGGER fail_sent_label BEFORE INSERT ON labels"
            " WHEN NEW.level = 'application' BEGIN SELECT RAISE(ABORT, 'disk full'); END"
        )
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
        assert _already_applied(client, offer_id).status_code == 500

        assert _state(engine, offer_id) == "triaged"
        assert _rows(engine) == ([], [], [])
        assert _titles(client, "to_review") == ["Data engineer"]

        with engine.begin() as connection:
            connection.exec_driver_sql("DROP TRIGGER fail_sent_label")
        assert _already_applied(client, offer_id).status_code == 201
    [application], labels, _ = _rows(engine)
    assert (application.state, len(labels)) == ("sent", 2)


@pytest.mark.parametrize("reasons", [["already_applied", "salary"], ["expired", "already_applied"]])
def test_already_applied_with_another_reason_answers_422(
    engine: Engine, client: TestClient, reasons: list[str]
):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)

    assert _decide(client, offer_id, "not_interested", reasons=reasons).status_code == 422

    assert _state(engine, offer_id) == "triaged"
    assert _rows(engine) == ([], [], [])


@pytest.mark.parametrize("reasons", [["already_applied"], ["already_applied", "salary"]])
def test_a_drop_cannot_use_already_applied(engine: Engine, client: TestClient, reasons: list[str]):
    offer_id = _offer(engine, "data-engineer", "triaged", score=82)
    assert _decide(client, offer_id, "interested").status_code == 201
    [application], _, _ = _rows(engine)

    response = client.post(f"/api/applications/{application.id}/drop", json={"reasons": reasons})

    assert response.status_code == 422
    [application], labels, _ = _rows(engine)
    assert (application.state, [label.decision for label in labels]) == ("created", ["interested"])
