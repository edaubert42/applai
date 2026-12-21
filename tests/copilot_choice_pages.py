"""A drafted application and the extension's pages, for the copilot's choices."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from copilot_pages import POSTING
from demo_cv import FRENCH, demo_cv_sources
from demo_profile import profile_without_cv_sources
from helpers import EXTENSION_ID
from letters import padded
from pivoine_filling import FORM, IDENTITY
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.models import Application, Offer
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile
from applai.texts.draft.agent import DRAFTING_MODEL

URL = "https://jobs.lever.co/brightlake/4f2a-data-engineer"


NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)


WHY: dict[str, Any] = {
    "label": "Pourquoi Brightlake ?", "type": "textarea", "required": True, "options": [],
}  # fmt: skip


LETTER: dict[str, Any] = {
    "label": "Lettre de motivation", "type": "file", "required": False, "options": []}  # fmt: skip


FIELDS = [*IDENTITY, WHY, LETTER]  # the question is field 6, the letter field 7


SENTENCE = {"text": "I built delivery time forecasting for 120 warehouses.", "facts": ["F3"]}


LETTER_SENTENCE = {"text": "Brightlake's library loans interest me.", "facts": ["F3"]}


DRAFTED = AgentResult(
    output={
        "answers": {"6": [SENTENCE]},
        "formal": False,
        "cover_letter": padded([[LETTER_SENTENCE]] * 3),
    },
    usage=Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600),
)


JUDGE_DOWN = AgentError("drafting_judge", FailureKind.TIMEOUT)  # never blocks


ENGLISH = "We are looking for a data engineer to build the pipelines of our team, with you."


def page(text: str) -> str:
    """The page of the fictional Brightlake's offer, its description text."""
    company = {"@type": "Organization", "name": "Brightlake"}
    posting = POSTING | {"description": f"<p>{text}</p>", "hiringOrganization": company}
    return (f'<html><head><script type="application/ld+json">{json.dumps(posting)}</script>'
            f"</head><body><main><p>{text}</p></main></body></html>")  # fmt: skip


PAGE, ENGLISH_PAGE = page(FRENCH), page(ENGLISH)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The demo profile with its French and English CV sources and a photo rule."""
    rule = "cv_photo_rule: Une photo pour les entreprises françaises, sinon aucune.\n"
    (tmp_path / "profile.yaml").write_text(f"{profile_without_cv_sources()}\n{rule}")
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    demo_cv_sources(tmp_path, "fr", "en")
    return tmp_path


def copilot_application(
    engine: Engine, fields: list[dict[str, Any]], language: str | None, photo: str | None = "auto",
    url: str = URL, state: str = "form_captured", title: str = "Data engineer",
) -> int:  # fmt: skip
    """A form_captured application to the fictional Brightlake, whose offer is in French,
    taken by copilot with these choices (none: never taken by copilot)."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title=title, company="Brightlake",
                      state="accepted", description=FRENCH, contract="CDI")  # fmt: skip
        session.add(offer)
        session.flush()
        copilot = {} if language is None else {
            "copilot_at": NOON, "copilot_tab_id": 812, "copilot_language": language,
            "copilot_photo": photo}  # fmt: skip
        application = Application(user_id=1, offer_id=offer.id, state=state,
                                  form_url=FORM, form_fields=fields, **copilot)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def draft_answers(
    engine: Engine, data_dir: Path, application_id: int, *results: Any
) -> FakeBackend:
    backend = FakeBackend(results)
    profile = load_profile(data_dir)
    draft_application(AgentRunner(backend), engine, application_id, profile, data_dir)
    return backend


def application_of(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)
