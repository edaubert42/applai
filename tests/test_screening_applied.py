"""A new offer the candidate already applied to is screened out with the rule already_applied:
a real database, the real screening and scan, the real app for « Écartées »."""

from collections.abc import Iterator
from itertools import count
from pathlib import Path
from typing import Any

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer
from applai.offers.screening import screen_offer
from applai.pipeline.scan import read_new_offer
from applai.profile import load_profile
from applai.watch.notion import applied_statuses
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
NOTION_YAML = """\
database_id: "11111111111111111111111111111111"
properties: {url: Lien, title: Poste, company: Entreprise, status: Statut}
sent_status: Postulé
keep_statuses: [Refusée]
"""
_urls = count()


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    (tmp_path / "notion.yaml").write_text(NOTION_YAML)
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


def _earlier(engine: Engine, title: str, company: str, **fields: Any) -> None:
    """An offer the old workflow handled (notion_status), or one applAI applied to (state)."""
    state = fields.pop("state", None)
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/old/{next(_urls)}", title=title,
                      company=company, origin="applai" if state else "old_workflow",
                      state="accepted" if state else "new", **fields)  # fmt: skip
        session.add(offer)
        session.flush()
        if state:
            session.add(Application(user_id=1, offer_id=offer.id, state=state))


def _new_offer(engine: Engine, title: str, company: str = "Northwind Labs") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/new/{next(_urls)}", title=title,
                      company=company, contract="CDI", location="Paris - 75",
                      work_mode="onsite", years_required=2)  # fmt: skip
        session.add(offer)
        session.flush()
        return offer.id


def _screen(engine: Engine, tmp_path: Path, offer_id: int) -> tuple[str, str | None]:
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        screen_offer(session, offer, load_profile(DEMO_DIR), applied_statuses(tmp_path))
        session.commit()
        return offer.state, offer.screened_rule


def test_an_offer_of_the_company_and_title_of_an_application_sent_is_screened_out(
    tmp_path: Path, engine: Engine
):
    _earlier(engine, "Agentic Builder", "Northwind Labs SAS", state="sent")
    offer_id = _new_offer(engine, "Agentic Builder H/F")

    assert _screen(engine, tmp_path, offer_id) == ("screened_out", "already_applied")

    app = create_app(tmp_path, frontend_dir=tmp_path / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        [card] = client.get("/api/review", params={"view": "screened_out"}).json()
    assert (card["id"], card["rule"]) == (offer_id, "already_applied")


def test_the_scan_screens_out_an_offer_of_a_title_the_old_workflow_sent_to(
    tmp_path: Path, engine: Engine
):
    _earlier(engine, "Agentic Builder (CDI, Paris)", "Northwind Labs", notion_status="Refusée")
    offer_id = _new_offer(engine, "Agentic Builder H/F")
    http = httpx2.Client(transport=httpx2.MockTransport(lambda r: httpx2.Response(404)))
    watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    errors: list[str] = []

    described = read_new_offer(engine, tmp_path, watch, load_profile(DEMO_DIR), offer_id, errors)

    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        assert (offer.state, offer.screened_rule) == ("screened_out", "already_applied")
    assert (described, errors) == (False, [])


CURLY = "\N{RIGHT SINGLE QUOTATION MARK}"


@pytest.mark.parametrize(("sent", "found"), [("'", CURLY), (CURLY, "'")])
def test_the_other_apostrophe_in_the_company_and_title_is_the_same_offer(
    tmp_path: Path, engine: Engine, sent: str, found: str
):
    name, title = "L{}Atelier Brumaire", "Chargé de l{}IA"
    _earlier(engine, title.format(sent), name.format(sent), state="sent")
    offer_id = _new_offer(engine, title.format(found), name.format(found))

    assert _screen(engine, tmp_path, offer_id) == ("screened_out", "already_applied")


@pytest.mark.parametrize(
    ("title", "company", "earlier"),
    [
        ("Data Engineer", "Northwind Labs", {"state": "sent"}),
        ("Agentic Engineer", "Northwind Labs", {"state": "sent"}),
        ("Agentic Builder", "Brightlake", {"state": "sent"}),
        ("Agentic Builder", "", {"state": "sent"}),
        ("Agentic Builder", "Northwind Labs", {"state": "drafted"}),
        ("Agentic Builder", "Northwind Labs", {"notion_status": "À faire"}),
    ],
    ids=["other_title", "other_words", "other_company", "no_company", "not_sent", "not_applied"],
)
def test_an_offer_that_is_not_the_same_title_at_the_same_company_is_not_screened_out(
    tmp_path: Path, engine: Engine, title: str, company: str, earlier: dict[str, str]
):
    _earlier(engine, "Agentic Builder", "Northwind Labs SAS", **earlier)
    offer_id = _new_offer(engine, title, company)

    assert _screen(engine, tmp_path, offer_id) == ("new", None)


@pytest.mark.parametrize(
    "title",
    ["AGENTIC BUILDER", "Agéntic-Builder", "Agentic Builder (H/F)", "Agentic Builder F/H",
     "Agentic Builder (CDI, Paris)", "Agentic Builder - H/F"],
)  # fmt: skip
def test_titles_are_compared_without_case_accents_punctuation_gender_mark_or_parentheses(
    tmp_path: Path, engine: Engine, title: str
):
    _earlier(engine, "Agentic Builder", "Northwind Labs", state="sent")
    offer_id = _new_offer(engine, title)

    assert _screen(engine, tmp_path, offer_id) == ("screened_out", "already_applied")
