"""A form whose step 1 alone was read in Chrome, its answer checked, and the candidate's answers
gate: what the tests of the pages the form_filler met past it share."""

from datetime import UTC, datetime

from chrome_reading import NAME, WHY, add_application
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import DraftAnswer, StateChange

WHY_TEXT = "J'ai construit la prévision des délais de livraison de 120 entrepôts."


def step_1_checked(engine: Engine) -> int:
    """Jeanne Dupont's application, step 1 read in Chrome alone, its answer checked."""
    read_at = datetime.now(UTC).replace(tzinfo=None)
    application_id = add_application(engine, state="answers_checked", form_fields=[NAME, WHY],
                                  read_in_chrome_at=read_at)  # fmt: skip
    with Session(engine) as session, session.begin():
        session.add(DraftAnswer(user_id=1, application_id=application_id, agent_run_id=None,
                                kind="question", field_index=1, label=WHY["label"],
                                sentences=[], text=WHY_TEXT, status="accepted"))  # fmt: skip
    return application_id


def check_answers(client: TestClient, application_id: int) -> list[tuple[int, str]]:
    """The candidate accepts every answer of the gate and closes it: those answers."""
    path = f"/api/applications/{application_id}"
    answers = client.get(f"{path}/draft").json()["answers"]
    for answer in answers:
        assert client.post(f"{path}/draft/{answer['id']}", json={"decision": "accept"}).is_success
    assert client.post(f"{path}/answers-checked").status_code == 204
    return [(answer["field_index"], answer["kind"]) for answer in answers]


def states(engine: Engine, application_id: int) -> list[str]:
    """The states the application moved to, in order."""
    with Session(engine) as session:
        query = select(StateChange.to_state).where(StateChange.application_id == application_id)
        return list(session.scalars(query.order_by(StateChange.id)))
