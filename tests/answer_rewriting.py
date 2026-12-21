"""What the tests of rewriting an answer on copilot share: a filled form, the stored answer, the
route that rewrites it, its labels, the models held while Drafting runs."""

import threading
from typing import Any

from chrome_reading import Chrome, get_application
from code_filling import (
    ALL_HELD,
    WHEN_TEXT,
    WHY_TEXT,
    planned_application,
    read_field,
    report_fills,
)
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentSpec, Usage
from applai.models import DraftAnswer, Label
from applai.orchestrator import ApplicationState

WHY = (5, "Pourquoi Northwind ?")
NOT_JUDGED = LookupError("the judge finds no result: the answer stays unjudged")
LETTER = read_field("Lettre de motivation", "textarea")


def paragraph(n: int) -> list[str]:
    """A letter's paragraph of 5 sentences, 70 words: 3 of them make a letter's body."""
    return [
        f"Chez Northwind, le projet {n}{k} a réduit de {k} jours les délais de livraison mesurés."
        for k in range(1, 6)
    ]


def lettered() -> list[AgentResult | Exception]:
    """Drafting's run, answering both questions and the letter, then its judge's, which fails."""
    answers = {
        "5": [{"text": WHY_TEXT, "facts": ["F3"]}],
        "6": [{"text": WHEN_TEXT, "facts": ["F3"]}],
    }
    letter = [[{"text": t, "facts": ["F3"]} for t in paragraph(n)] for n in (1, 2, 3)]
    output = {"answers": answers, "cover_letter": letter, "formal": False}
    return [AgentResult(output=output, usage=Usage(model="claude-opus-5-5")), NOT_JUDGED]


def redrafted(field: int, *texts: str) -> list[AgentResult | Exception]:
    """Drafting's run writing a field's text again, then its judge's, which fails."""
    output = {"answers": {str(field): [{"text": text, "facts": ["F3"]} for text in texts]}}
    return [AgentResult(output=output, usage=Usage(model="claude-opus-5-5")), NOT_JUDGED]


def filled_application(client: TestClient, engine: Engine) -> int:
    """Northwind's form planned, then filled whole by code; Review runs and fails."""
    aid = planned_application(client, engine)
    assert report_fills(client, aid, ALL_HELD).status_code == 204
    assert get_application(engine, aid).state == ApplicationState.FILLED
    return aid


def stored_answer(engine: Engine, aid: int, field: int) -> DraftAnswer:
    with Session(engine) as session:
        query = select(DraftAnswer).where(
            DraftAnswer.application_id == aid, DraftAnswer.field_index == field
        )
        return session.scalars(query).one()


def rewrite_answer(
    client: TestClient, aid: int, field: int, passage: str, text: str, **more: Any
) -> Any:
    answer_id = stored_answer(client.app.state.engine, aid, field).id  # type: ignore[attr-defined]
    remark = {"answer_id": answer_id, "passage": passage, "text": text} | more
    return client.post(f"/api/applications/{aid}/rewrite", json={"remarks": [remark]})


def answer_labels(engine: Engine, aid: int) -> list[tuple[str, bool, str | None, str | None]]:
    with Session(engine) as session:
        query = select(Label).where(Label.application_id == aid, Label.level == "answers")
        return [(x.decision, x.correction, x.passage, x.note) for x in session.scalars(query)]


class Held(Chrome):
    """The models, whose Drafting runs wait while free is cleared."""

    def __init__(self, *results: AgentResult | Exception) -> None:
        super().__init__(*results)
        self.free, self.drafting = threading.Event(), threading.Event()
        self.free.set()

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting" and not self.free.is_set():
            self.drafting.set()
            self.free.wait(30)
        return super().run(spec)
