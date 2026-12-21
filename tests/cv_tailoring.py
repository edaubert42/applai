"""What the tests of CV tailoring share: the demo data directory, a tailoring result, a drafted
application, the changes it stored, the served PDF's text and images."""

import io
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from demo_cv import FRENCH, demo_cv_sources
from demo_profile import DEMO_DIR, profile_without_cv_sources
from helpers import EXTENSION_ID
from pivoine_filling import FORM, IDENTITY
from pypdf import PdfReader
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.models import Application, CvChange, Offer
from applai.profile import Profile, load_profile
from applai.texts.cv_tailoring import CV_TAILORING_MODEL
from applai.texts.drafting import draft_application

BULLETS = "experience[0].bullets"  # the demo's: Pipelines, Mise en place, Animation
FORECAST = "Prévision des délais de livraison pour 120 entrepôts."  # F3's, validated
CONTRACT_INTRO = yaml.safe_load((DEMO_DIR / "cv" / "cv_fr.yaml").read_text())["summary"]
INTRO = (
    "Data engineer depuis six ans, je construis des pipelines fiables pour la logistique, dont"
    " la prévision des délais de livraison de 120 entrepôts. Je cherche un poste à Lyon."
)
SETTINGS = f"extension_id: {EXTENSION_ID}\n"
TITLE_45 = "Data Solutions & Automation Engineer Platform"
TITLE_46 = "Data Solutions & Automation Engineer Platforms"
WIDE = "WORKFLOW AUTOMATION AND DATA QUALITY MANAGER"  # 44 capitals: two lines beside the photo


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The demo profile with its French CV source and a photo rule; bullets may be reworded."""
    profile = profile_without_cv_sources()
    rule = "cv_photo_rule: Une photo pour les entreprises françaises, sinon aucune.\n"
    (tmp_path / "profile.yaml").write_text(f"{profile}\n{rule}")
    (tmp_path / "settings.yaml").write_text(f"{SETTINGS}cv_reword_bullets: true\n")
    demo_cv_sources(tmp_path, "fr")
    return tmp_path


def cv_change(op: str, path: str, order: list[int] | None = None, text: str | None = None,
              facts: tuple[str, ...] = ()) -> dict[str, Any]:  # fmt: skip
    return {"op": op, "path": path, "order": order, "text": text, "facts": list(facts)}


def tailored_cv(*changes: dict[str, Any], headline: str = "Analytics engineer",
                photo: str = "without", intro: str | None = None,
                intro_facts: tuple[str, ...] = ()) -> AgentResult:  # fmt: skip
    output = {"headline": headline, "photo": photo, "photo_reason": "La règle du profil.",
              "intro": intro, "intro_facts": list(intro_facts),
              "changes": list(changes)}  # fmt: skip
    usage = Usage(model=CV_TAILORING_MODEL, duration_ms=8000, input_tokens=5000, output_tokens=400)
    return AgentResult(output=output, usage=usage)


def drafted(engine: Engine, data_dir: Path, *results: AgentResult,
            profile: Profile | None = None, title: str = "Analytics engineer",
            company: str = "Pivoine Analytics", contract: str | None = "CDI",
            backend: FakeBackend | None = None) -> int:  # fmt: skip
    """A form_captured application with nothing to draft, drafted: only CV tailoring runs."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title=title, company=company, state="accepted",
                      description=FRENCH, contract=contract)  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="form_captured",
                                  form_url=FORM, form_fields=IDENTITY)  # fmt: skip
        session.add(application)
        session.flush()
        application_id = application.id
    runner = AgentRunner(backend or FakeBackend(results))
    draft_application(runner, engine, application_id, profile or load_profile(data_dir), data_dir)
    return application_id


def flat_text(pdf: bytes) -> str:
    return " ".join(" ".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
                    .split())  # fmt: skip


def images(pdf: bytes) -> int:
    return sum(len(page.images) for page in PdfReader(io.BytesIO(pdf)).pages)


def cv_changes(engine: Engine) -> list[CvChange]:
    with Session(engine) as session:
        return list(session.scalars(select(CvChange).order_by(CvChange.id)))


def cv_application(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)
