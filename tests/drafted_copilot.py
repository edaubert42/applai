"""A copilot over a drafted application, and the agents it runs."""

from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from demo_cv import FRENCH
from fast_apply_forms import result
from pivoine_filling import ANSWER, FORM, IDENTITY, QUESTION, form_field
from pivoine_filling import data_dir as data_dir
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend
from applai.models import AgentRun, Application, Offer
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile

EXPECT = form_field("Qu'attendez-vous de ce poste ?", "textarea")  # field 7: no fact answers it


FIELDS = [*IDENTITY, QUESTION, EXPECT]


UNSAID = {"missing": "Les faits ne disent pas ce qu'elle attend."}


DRAFTED = result({"answers": {"6": [{"text": ANSWER, "facts": ["F3"]}], "7": UNSAID}})


FLAGGED = result({"verdicts": [{"supported": False, "reason": "Les 120 entrepôts ?"}]})


def copilot_application(engine: Engine, state: str = "form_captured", **values: Any) -> int:
    """An application of the fictional Pivoine Analytics that copilot took, put in state."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics", description=FRENCH,
                      contract="CDI", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        values = {"form_fields": FIELDS, "copilot_at": datetime(2026, 12, 7, 9, 0),
                  "copilot_tab_id": 7, "copilot_language": "fr", "copilot_photo": "auto",
                  **values}  # fmt: skip
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM,
                                  **values)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def drafted_application(engine: Engine, data_dir: Path, *results: AgentResult) -> int:
    """A copilot application drafted by Drafting from form_captured: its answers gate."""
    application_id = copilot_application(engine)
    runner = AgentRunner(FakeBackend(results))
    draft_application(runner, engine, application_id, load_profile(data_dir), data_dir)
    return application_id


def agents_run(engine: Engine, application_id: int) -> list[str]:
    with Session(engine) as session:
        query = select(AgentRun.agent).where(AgentRun.application_id == application_id)
        return list(session.scalars(query.order_by(AgentRun.id)))
