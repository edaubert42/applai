import threading
from datetime import date, datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from reply_mails import SENT_AT, sent_application
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.app import create_app
from applai.models import Application, CompanyRating, DraftAnswer, Offer, OfferOrigin, StateChange
from applai.orchestrator import ApplicationState
from applai.watch.scan import Watch

GROUPS = [
    "in_progress",
    "waiting",
    "interviews",
    "exchanges",
    "sent",
    "refused",
    "dropped",
    "archived",
]


def _application(
    engine: Engine,
    slug: str,
    state: str,
    changed_at: datetime = datetime(2026, 11, 10, 9, 0),
    user_id: int = 1,
    contract: str | None = None,
    logo: str | None = None,
) -> int:
    """An application of the fictional Brindille Logistique, and its latest state change.

    Returns the offer's id.
    """
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id,
            url=f"https://jobs.example.org/brindille-logistique/{slug}",
            title=slug.replace("-", " ").capitalize(),
            company="Brindille Logistique",
            contract=contract,
            logo=logo,
            state="accepted",
        )
        session.add(offer)
        session.flush()
        application = Application(user_id=user_id, offer_id=offer.id, state=state)
        session.add(application)
        session.flush()
        session.add(
            StateChange(
                user_id=user_id,
                offer_id=offer.id,
                application_id=application.id,
                from_state=None,
                to_state=state,
                actor="candidate",
                changed_at=changed_at,
            )
        )
        return offer.id


def _old_workflow_offer(
    engine: Engine,
    slug: str,
    status: str | None,
    updated_at: datetime,
    sent_on: date | None = None,
) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=f"https://jobs.example.org/brindille-logistique/{slug}",
            title=slug.replace("-", " ").capitalize(),
            company="Brindille Logistique",
            origin=OfferOrigin.OLD_WORKFLOW,
            notion_status=status,
            notion_sent_on=sent_on,
            updated_at=updated_at,
        )
        session.add(offer)
        session.flush()
        return offer.id


def _board(client: TestClient) -> dict[str, list[dict[str, Any]]]:
    response = client.get("/api/applications")
    assert response.status_code == 200
    return response.json()


def _titles(board: dict[str, list[dict[str, Any]]], group: str) -> list[str]:
    return [row["title"] for row in board[group]]


def test_applications_come_in_four_groups_by_state_newest_change_first(
    engine: Engine, client: TestClient
):
    _application(engine, "gestionnaire-de-flotte", "drafted", datetime(2026, 11, 3, 9, 0))
    _application(engine, "analyste-logistique", "validated", datetime(2026, 11, 5, 9, 0))
    _application(engine, "chef-de-quai", "filled", datetime(2026, 11, 4, 9, 0))
    _application(engine, "planificateur-transport", "sent", datetime(2026, 11, 1, 9, 0))
    _application(engine, "responsable-entrepot", "sent", datetime(2026, 11, 2, 9, 0))
    _application(engine, "assistant-douane", "dropped", datetime(2026, 11, 6, 9, 0))
    _application(engine, "autre-candidat", "sent", datetime(2026, 11, 7, 9, 0), user_id=2)

    board = _board(client)

    assert list(board) == GROUPS
    assert _titles(board, "waiting") == ["Analyste logistique", "Gestionnaire de flotte"]
    assert _titles(board, "in_progress") == ["Chef de quai"]
    assert _titles(board, "sent") == ["Responsable entrepot", "Planificateur transport"]
    assert _titles(board, "dropped") == ["Assistant douane"]


def test_sent_at_is_the_date_of_the_send_which_a_refusal_and_its_undo_keep(
    engine: Engine, client: TestClient
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    sent_on = SENT_AT.strftime("%Y-%m-%dT%H:%M:%SZ")
    _application(engine, "chef-de-quai", "validated")
    _old_workflow_offer(engine, "agent-de-transit", "Candidature envoyée", datetime(2026, 11, 9, 8))

    def dates() -> dict[str, str | None]:
        board = _board(client)
        return {row["title"]: row["sent_at"] for group in GROUPS for row in board[group]}

    expected = {"Data Engineer": sent_on, "Chef de quai": None, "Agent de transit": None}
    assert dates() == expected
    assert client.post(f"/api/applications/{app_id}/refusal").status_code == 204
    assert _titles(_board(client), "refused") == ["Data Engineer"]
    assert dates() == expected
    assert client.delete(f"/api/applications/{app_id}/refusal").status_code == 204
    assert sorted(_titles(_board(client), "sent")) == ["Agent de transit", "Data Engineer"]
    assert dates() == expected


def test_each_application_state_has_its_group(engine: Engine, client: TestClient):
    for state in ApplicationState:
        _application(engine, "offre-" + state.value.replace("_", "-"), state.value)

    board = _board(client)

    placed = {row["state"]: group for group in GROUPS for row in board[group]}
    assert placed == {
        "created": "in_progress",
        "form_captured": "in_progress",
        "answers_checked": "in_progress",
        "filled": "in_progress",
        "drafted": "waiting",
        "reviewed": "waiting",
        "form_checked": "waiting",
        "validated": "waiting",
        "sent": "sent",
        "refused": "refused",
        "dropped": "dropped",
    }


def test_a_row_has_the_offers_company_title_link_and_the_last_change(
    engine: Engine, client: TestClient
):
    offer_id = _application(engine, "chef-de-quai", "drafted", datetime(2026, 11, 4, 9, 30))

    [row] = _board(client)["waiting"]

    assert row.pop("id") > 0
    assert row == {
        "offer_id": offer_id,
        "url": "https://jobs.example.org/brindille-logistique/chef-de-quai",
        "title": "Chef de quai",
        "company": "Brindille Logistique",
        "state": "drafted",
        "origin": "applai",
        "changed_at": "2026-11-04T09:30:00Z",
        "form_url": None,
        "form_url_error": None,
        "form_agent_error": None,
        "form_agent_reason": None,
        "lists_without_choices": 0,
        "fill_error": None,
        "draft_error": None,
        "review_error": None,
        "send_error": None,
        "offer_closed": False,
        "running": None,
        "agent_state": None,
        "waiting_on": None,
        "blocked": None,
        "cause": None,
        "reasons": [],
        "note": None,
        "duplicate_of": None,
        "tab_open": None,
        "contract_type": None,
        "logo": None,
        "glassdoor": None,
        "fast_apply_at": None,
        "fast_apply_stopped": None,
        "copilot_at": None,
        "by_hand_at": None,
        "language": None,
        "cv_title": None,
        "sent_outside": False,
        "send_authorized": False,
        "refusal_quote": None,
        "refusal_received_at": None,
        "acknowledged_at": None,
        "interview_at": None,
        "exchange_at": None,
        "process": None,
        "round_position": None,
        "round_count": 0,
        "rounds": [],
        "answer_late": None,
        "archived_at": None,
        "sent_at": None,
        "sent_on": None,
    }


def test_a_failed_send_is_listed_with_its_error_until_the_send_is_authorized_again(
    tmp_path: Path, engine: Engine
):
    extension_id = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
    (tmp_path / "settings.yaml").write_text(f"extension_id: {extension_id}\n")
    extension = {"Origin": f"chrome-extension://{extension_id}"}
    form = "https://jobs.lever.co/brindille/1/apply"
    offer_id = _application(engine, "chef-de-quai", "validated")
    with Session(engine) as session, session.begin():
        session.scalars(select(Application)).one().form_url = form
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        [row] = _board(client)["waiting"]
        application_id = row["id"]
        assert row["send_error"] is None
        client.post(f"/api/applications/{application_id}/authorize-send")
        failure = client.post(
            f"/api/browser/sends/{application_id}/failure",
            json={"reason": "not_confirmed"}, headers=extension,
        )  # fmt: skip
        assert failure.status_code == 204

        [row] = _board(client)["waiting"]
        assert (row["offer_id"], row["state"], row["send_error"]) == (
            offer_id, "validated", "send_not_confirmed"
        )  # fmt: skip

        for _ in range(2):
            authorized = client.post(f"/api/applications/{application_id}/authorize-send")
            assert authorized.status_code == 204
        [row] = _board(client)["waiting"]
        assert row["send_error"] is None
        queued = client.get("/api/browser/sends", headers=extension).json()
        assert queued == [
            {"application_id": application_id, "url": form, "tab_id": None, "labels": []}
        ]


def test_a_row_carries_its_offers_logo_as_the_review_cards_do(engine: Engine, client: TestClient):
    _application(engine, "chef-de-quai", "sent", logo="brindille-logistique.png")

    [row] = _board(client)["sent"]

    assert row["logo"] == "brindille-logistique.png"


def test_a_row_without_a_logo_shows_the_one_kept_for_its_company(
    engine: Engine, client: TestClient, tmp_path: Path
):
    (tmp_path / "logos").mkdir()
    (tmp_path / "logos" / "brindille-logistique.png").write_bytes(b"\x89PNG")
    _application(engine, "chef-de-quai", "sent")
    _old_workflow_offer(
        engine, "stage-agent-de-transit", "Candidature envoyée", datetime(2026, 11, 9, 8, 0)
    )

    board = _board(client)

    logos = [row["logo"] for group in GROUPS for row in board[group]]
    assert logos == ["brindille-logistique.png"] * 2


def test_a_row_carries_its_companys_glassdoor_rating_and_page_as_the_review_cards_do(
    engine: Engine, client: TestClient
):
    page = "https://www.glassdoor.fr/Présentation/Travailler-chez-Brindille-Logistique-EI_IE100.11,25.htm"
    _application(engine, "chef-de-quai", "sent")
    with Session(engine) as session, session.begin():
        session.add(
            CompanyRating(
                user_id=1,
                company="Brindille Logistique",
                names=["brindille logistique"],
                rating=4.3,
                url=page,
                read_at=datetime(2026, 11, 1),
                due_at=datetime(2026, 12, 1),
            )
        )
    other = _application(engine, "analyste", "drafted")
    with Session(engine) as session, session.begin():
        session.get_one(Offer, other).company = "Pivoine Analytics"

    board = _board(client)

    assert [row["glassdoor"] for row in board["sent"]] == [{"rating": 4.3, "url": page}]
    assert [row["glassdoor"] for row in board["waiting"]] == [None]


def test_a_row_carries_its_offers_contract_type_as_the_review_cards_do(
    engine: Engine, client: TestClient
):
    _application(engine, "chef-de-quai", "drafted", contract="CDI")
    _application(engine, "analyste-logistique", "filled", contract="CDD")
    _application(engine, "stage-assistant-douane", "sent")  # no contract: its title says it
    _application(engine, "alternance-planificateur", "dropped", contract="Alternance")
    _application(engine, "gestionnaire-de-flotte", "validated")
    _old_workflow_offer(
        engine, "stage-agent-de-transit", "Candidature envoyée", datetime(2026, 11, 9, 8, 0)
    )

    board = _board(client)
    types = {row["title"]: row["contract_type"] for group in GROUPS for row in board[group]}

    assert types == {
        "Chef de quai": "permanent",
        "Analyste logistique": "fixed_term",
        "Stage assistant douane": "internship",
        "Alternance planificateur": "apprenticeship",
        "Gestionnaire de flotte": None,
        "Stage agent de transit": "internship",
    }


def test_the_last_change_is_the_latest_state_change_of_the_application(
    engine: Engine, client: TestClient
):
    offer_id = _application(engine, "chef-de-quai", "drafted", datetime(2026, 11, 4, 9, 0))
    with Session(engine) as session, session.begin():
        application = session.scalars(
            select(Application).where(Application.offer_id == offer_id)
        ).one()
        for day in (8, 6):  # stored out of order on purpose
            session.add(
                StateChange(
                    user_id=1,
                    offer_id=offer_id,
                    application_id=application.id,
                    from_state="form_captured",
                    to_state="drafted",
                    actor="drafting",
                    changed_at=datetime(2026, 11, day, 9, 0),
                )
            )

    [row] = _board(client)["waiting"]

    assert row["changed_at"] == "2026-11-08T09:00:00Z"


def test_applications_changed_together_are_ordered_by_id_newest_first(
    engine: Engine, client: TestClient
):
    same = datetime(2026, 11, 4, 9, 0)
    _application(engine, "chef-de-quai", "drafted", same)
    _application(engine, "assistant-douane", "drafted", same)

    assert _titles(_board(client), "waiting") == ["Assistant douane", "Chef de quai"]


def test_an_old_workflow_offer_without_a_notion_status_is_archived_with_its_origin(
    engine: Engine, client: TestClient
):
    offer_id = _old_workflow_offer(engine, "agent-de-transit", None, datetime(2026, 11, 9, 8))
    _application(engine, "chef-de-quai", "filled", datetime(2026, 11, 4, 9, 0))

    board = _board(client)

    assert _titles(board, "in_progress") == ["Chef de quai"]
    assert board["archived"] == [
        {
            "id": None,
            "offer_id": offer_id,
            "url": "https://jobs.example.org/brindille-logistique/agent-de-transit",
            "title": "Agent de transit",
            "company": "Brindille Logistique",
            "state": None,
            "origin": "old_workflow",
            "changed_at": "2026-11-09T08:00:00Z",
            "form_url": None,
            "form_url_error": None,
            "form_agent_error": None,
            "form_agent_reason": None,
            "lists_without_choices": 0,
            "fill_error": None,
            "draft_error": None,
            "review_error": None,
            "send_error": None,
            "offer_closed": False,
            "running": None,
            "agent_state": None,
            "waiting_on": None,
            "blocked": None,
            "cause": None,
            "reasons": [],
            "note": None,
            "duplicate_of": None,
            "tab_open": None,
            "contract_type": None,
            "logo": None,
            "glassdoor": None,
            "fast_apply_at": None,
            "fast_apply_stopped": None,
            "copilot_at": None,
            "by_hand_at": None,
            "language": None,
            "cv_title": None,
            "sent_outside": False,
            "send_authorized": False,
            "refusal_quote": None,
            "refusal_received_at": None,
            "acknowledged_at": None,
            "interview_at": None,
            "exchange_at": None,
            "process": None,
            "round_position": None,
            "round_count": 0,
            "rounds": [],
            "answer_late": None,
            "archived_at": None,
            "sent_at": None,
            "sent_on": None,
        }
    ]
    assert board["sent"] == []


def test_an_old_workflow_offer_sent_in_notion_is_sent_and_a_to_do_one_is_not_listed(
    engine: Engine, client: TestClient
):
    _old_workflow_offer(engine, "agent-de-transit", "Candidature envoyée", datetime(2026, 11, 9, 8))
    _old_workflow_offer(engine, "chef-de-quai", "A postuler ASAP", datetime(2026, 11, 8, 8))

    board = _board(client)

    assert _titles(board, "sent") == ["Agent de transit"]
    assert board["archived"] == []  # « A postuler ASAP » is read and triaged: on review
    assert board["in_progress"] == []


def test_an_old_workflow_row_is_dated_and_sorted_by_the_day_notion_says_it_was_sent(
    engine: Engine, client: TestClient
):
    synced_on = datetime(2026, 11, 30, 9, 30)  # the sync that changed it last
    _old_workflow_offer(
        engine, "agent-de-transit", "Candidature envoyée", synced_on, date(2026, 11, 7)
    )
    _old_workflow_offer(engine, "chef-de-quai", "Candidature envoyée", datetime(2026, 11, 9, 8))

    rows = _board(client)["sent"]

    assert [(row["title"], row["changed_at"], row["sent_on"]) for row in rows] == [
        ("Chef de quai", "2026-11-09T08:00:00Z", None),  # no day in Notion: its last change
        ("Agent de transit", "2026-11-07T12:00:00Z", "2026-11-07"),
    ]


def test_an_offer_found_by_applai_without_an_application_is_not_listed(
    engine: Engine, client: TestClient
):
    with Session(engine) as session, session.begin():
        session.add(
            Offer(
                user_id=1,
                url="https://jobs.example.org/brindille-logistique/triee",
                title="Triée",
                company="Brindille Logistique",
                state="triaged",
            )
        )

    assert _board(client) == {group: [] for group in GROUPS}


def test_accepting_an_offer_puts_its_application_in_progress(engine: Engine, client: TestClient):
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/brindille-logistique/chef-de-quai",
            title="Chef de quai",
            company="Brindille Logistique",
            state="later",
        )
        session.add(offer)
        session.flush()
        offer_id = offer.id

    response = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})
    assert response.status_code == 201

    [row] = _board(client)["in_progress"]
    assert (row["offer_id"], row["state"], row["origin"]) == (offer_id, "created", "applai")


def _runner_client(tmp_path: Path, backend: FakeBackend) -> tuple[AgentRunner, TestClient]:
    runner = AgentRunner(backend)
    watch = Watch(http=httpx2.Client(), runner=runner, ms_client_id=None)
    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend", watch=watch)
    return runner, TestClient(app, base_url="http://127.0.0.1")


def _spec(agent: str) -> AgentSpec:
    return AgentSpec(
        name=agent,
        model="sonnet",
        effort="medium",
        system_prompt="Work on the form of Brindille Logistique.",
        json_schema={"type": "object"},
        input="Form of Brindille Logistique",
    )


def _application_id(engine: Engine, offer_id: int) -> int:
    with Session(engine) as session:
        return session.scalars(select(Application.id).where(Application.offer_id == offer_id)).one()


def test_a_row_names_the_agent_running_on_it_until_its_run_ends(engine: Engine, tmp_path: Path):
    hold = threading.Event()
    backend = FakeBackend([AgentResult(output={}, usage=Usage(model="sonnet"))], hold)
    runner, client = _runner_client(tmp_path, backend)
    running = _application_id(engine, _application(engine, "chef-de-quai", "answers_checked"))
    _application(engine, "assistant-douane", "answers_checked")

    with client:
        thread = threading.Thread(
            target=lambda: runner.run_agent(_spec("filling"), application_id=running), daemon=True
        )
        thread.start()
        assert backend.started.wait(10)

        during = {row["title"]: row["running"] for row in _board(client)["in_progress"]}
        hold.set()
        thread.join(10)
        after = {row["title"]: row["running"] for row in _board(client)["in_progress"]}

    assert during == {"Chef de quai": "filling", "Assistant douane": None}
    assert after == {"Chef de quai": None, "Assistant douane": None}


def test_a_run_that_fails_leaves_its_row_not_running_and_in_the_same_state(
    engine: Engine, tmp_path: Path
):
    runner, client = _runner_client(
        tmp_path, FakeBackend([AgentError("review", FailureKind.UNKNOWN)])
    )
    application_id = _application_id(engine, _application(engine, "chef-de-quai", "filled"))

    with client:
        with pytest.raises(AgentError):
            runner.run_agent(_spec("review"), application_id=application_id)
        [row] = _board(client)["in_progress"]

    assert (row["running"], row["state"]) == (None, "filled")


def test_a_row_carries_why_drafting_failed(engine: Engine, client: TestClient):
    offer_id = _application(engine, "chef-de-quai", "form_captured")
    with Session(engine) as session, session.begin():
        application = session.scalars(
            select(Application).where(Application.offer_id == offer_id)
        ).one()
        application.draft_error = "the agent broke"

    [row] = _board(client)["in_progress"]

    assert row["draft_error"] == "the agent broke"


def _stop(engine: Engine, offer_id: int, closed: bool = False, **fields: Any) -> None:
    """Set the failures of the application of an offer, and close the offer's page if asked."""
    with Session(engine) as session, session.begin():
        application = session.scalars(
            select(Application).where(Application.offer_id == offer_id)
        ).one()
        for name, value in fields.items():
            setattr(application, name, value)
        if closed:
            session.get_one(Offer, offer_id).closed_at = datetime(2026, 11, 11, 9, 0)


def _answer(
    engine: Engine, offer_id: int, status: str, flagged: int = 0, field_index: int = 0
) -> None:
    sentences = [{"text": f"Phrase {n}.", "facts": ["F1"]} for n in range(3)]
    issues = [{"sentence": n, "reason": "not supported"} for n in range(flagged)]
    with Session(engine) as session, session.begin():
        application = session.scalars(
            select(Application).where(Application.offer_id == offer_id)
        ).one()
        session.add(
            DraftAnswer(
                user_id=1,
                application_id=application.id,
                kind="question",
                field_index=field_index,
                label="Pourquoi Brindille Logistique ?",
                sentences=[] if status == "missing" else sentences,
                text="" if status == "missing" else "Phrase 0. Phrase 1. Phrase 2.",
                status=status,
                judge_issues=issues,
            )
        )


def _cause(client: TestClient) -> dict[str, Any] | None:
    [row] = [row for rows in _board(client).values() for row in rows]
    return row["cause"]


def test_a_drafted_row_counts_its_questions_to_complete(engine: Engine, client: TestClient):
    offer_id = _application(engine, "chef-de-quai", "drafted")
    _answer(engine, offer_id, "missing", field_index=0)
    _answer(engine, offer_id, "missing", field_index=1)
    _answer(engine, offer_id, "pending", field_index=2)
    _answer(
        engine, offer_id, "edited", field_index=3
    )  # the candidate wrote it: nothing to complete

    assert _cause(client) == {"code": "questions_missing", "count": 2}


def test_a_drafted_row_counts_the_sentences_the_judge_doubts_on_pending_answers(
    engine: Engine, client: TestClient
):
    offer_id = _application(engine, "chef-de-quai", "drafted")
    _answer(engine, offer_id, "pending", flagged=2, field_index=0)
    _answer(engine, offer_id, "pending", flagged=1, field_index=1)
    _answer(engine, offer_id, "accepted", flagged=2, field_index=2)  # the candidate decided

    assert _cause(client) == {"code": "sentences_flagged", "count": 3}


def test_questions_to_complete_come_before_sentences_to_check(engine: Engine, client: TestClient):
    offer_id = _application(engine, "chef-de-quai", "drafted")
    _answer(engine, offer_id, "pending", flagged=1, field_index=0)
    _answer(engine, offer_id, "missing", field_index=1)

    assert _cause(client) == {"code": "questions_missing", "count": 1}


def test_a_drafted_row_with_nothing_to_complete_or_check_has_no_cause(
    engine: Engine, client: TestClient
):
    offer_id = _application(engine, "chef-de-quai", "drafted")
    _answer(engine, offer_id, "pending")

    assert _cause(client) is None


CLOSED_SENTENCE = "La page dit que l'offre n'est plus ouverte."


@pytest.mark.parametrize(
    ("state", "fields", "closed", "code"),
    [
        ("created", {"form_url_error": "form_sign_in_needed"}, False, "sign_in"),
        ("created", {"form_agent_error": "form_agent_sign_in"}, False, "sign_in"),
        ("answers_checked", {"fill_error": "fill_sign_in_needed"}, False, "sign_in"),
        ("created", {"form_agent_error": "form_agent_captcha"}, False, "captcha"),
        (
            "created",
            {"form_agent_error": "form_agent_failed", "form_agent_reason": CLOSED_SENTENCE},
            False,
            "closed",
        ),
        ("created", {}, True, "closed"),
        (
            "created",
            {"form_agent_error": "form_agent_chrome", "form_agent_reason": "Chrome injoignable."},
            False,
            "step_failed",
        ),
        ("created", {"form_url_error": "form_not_read"}, False, "no_form"),
        ("created", {"form_url_error": "form_not_allowed"}, False, "no_form"),
        ("created", {"form_agent_error": "form_agent_timeout"}, False, "step_failed"),
        ("form_captured", {"draft_error": "agent drafting failed: x"}, False, "step_failed"),
        ("answers_checked", {"fill_error": "fill_not_filled"}, False, "step_failed"),
        ("filled", {"review_error": "review_failed"}, False, "step_failed"),
        ("validated", {"send_error": "send_not_confirmed"}, False, "step_failed"),
        ("answers_checked", {"form_url_error": "form_page_not_read"}, False, "step_failed"),
    ],
)
def test_a_row_shows_the_one_cause_of_its_failure(
    engine: Engine, client: TestClient, state: str, fields: dict[str, Any], closed: bool, code: str
):
    offer_id = _application(engine, "chef-de-quai", state)
    _stop(engine, offer_id, closed, **fields)

    assert _cause(client) == {"code": code, "count": None}


@pytest.mark.parametrize(
    ("state", "fields", "closed", "code"),
    [
        (
            "created",
            {"form_url_error": "form_sign_in_needed", "draft_error": "x", "send_error": "y"},
            True,
            "sign_in",
        ),
        ("created", {"form_url_error": "form_not_read", "draft_error": "x"}, True, "closed"),
        ("created", {"form_url_error": "form_not_read", "draft_error": "x"}, False, "no_form"),
        (
            "answers_checked",
            {"fill_error": "fill_not_filled", "review_error": "x"},
            False,
            "step_failed",
        ),
    ],
)
def test_a_row_with_several_failures_shows_the_first_cause_in_the_tables_order(
    engine: Engine, client: TestClient, state: str, fields: dict[str, Any], closed: bool, code: str
):
    offer_id = _application(engine, "chef-de-quai", state)
    _stop(engine, offer_id, closed, **fields)

    assert _cause(client)["code"] == code  # type: ignore[index]


def test_a_cause_goes_once_the_failure_is_gone(engine: Engine, client: TestClient):
    offer_id = _application(engine, "chef-de-quai", "form_captured")
    _stop(engine, offer_id, draft_error="agent drafting failed: x")
    before = _cause(client)

    _stop(engine, offer_id, draft_error=None)

    assert (before, _cause(client)) == ({"code": "step_failed", "count": None}, None)


@pytest.mark.parametrize("state", ["sent", "dropped"])
def test_a_sent_or_dropped_row_has_no_cause(engine: Engine, client: TestClient, state: str):
    offer_id = _application(engine, "chef-de-quai", state)
    _stop(engine, offer_id, True, send_error="send_not_confirmed")

    assert _cause(client) is None


def test_a_form_found_later_is_a_wait_not_a_cause(engine: Engine, client: TestClient):
    offer_id = _application(engine, "chef-de-quai", "created")
    _stop(engine, offer_id, form_url_error="linkedin_waiting")  # the extension reads it

    assert _cause(client) is None


def test_an_old_workflow_row_has_no_cause(engine: Engine, client: TestClient):
    _old_workflow_offer(
        engine, "ancienne-offre", "Candidature envoyée", datetime(2026, 11, 10, 9, 0)
    )

    assert _cause(client) is None


def test_a_copilot_application_carries_its_copilot_timestamp(engine: Engine, client: TestClient):
    offer_id = _application(engine, "chef-de-quai", "filled")
    with Session(engine) as session, session.begin():
        application = session.scalars(
            select(Application).where(Application.offer_id == offer_id)
        ).one()
        application.copilot_at = datetime(2026, 11, 12, 14, 15)

    [row] = _board(client)["in_progress"]

    assert row["copilot_at"] == "2026-11-12T14:15:00Z"
    assert row["sent_outside"] is False


def test_a_sent_outside_application_is_marked_sent_outside_while_a_normal_send_is_not(
    engine: Engine, client: TestClient
):
    outside_offer = _application(engine, "chef-de-quai", "drafted")
    normal_offer = _application(engine, "agent-de-transit", "validated")
    with Session(engine) as session:
        outside_id = session.scalars(
            select(Application.id).where(Application.offer_id == outside_offer)
        ).one()
        normal_id = session.scalars(
            select(Application.id).where(Application.offer_id == normal_offer)
        ).one()

    assert client.post(f"/api/applications/{outside_id}/sent-outside").status_code == 204
    assert client.post(f"/api/applications/{normal_id}/sent").status_code == 204

    by_title = {row["title"]: row for row in _board(client)["sent"]}

    assert by_title["Chef de quai"]["sent_outside"] is True
    assert by_title["Agent de transit"]["sent_outside"] is False


def test_declining_as_already_applied_marks_the_sent_row_sent_outside(
    engine: Engine, client: TestClient
):
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url="https://jobs.example.org/brindille-logistique/cariste",
            title="Cariste",
            company="Brindille Logistique",
            state="triaged",
        )
        session.add(offer)
        session.flush()
        offer_id = offer.id

    response = client.post(
        f"/api/offers/{offer_id}/decision",
        json={"decision": "not_interested", "reasons": ["already_applied"]},
    )
    assert response.status_code == 201

    [row] = _board(client)["sent"]

    assert (row["title"], row["sent_outside"]) == ("Cariste", True)
