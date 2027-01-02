"""Before the click, the preview says how many times the candidate already applied at the offer's
company, by the To review card's rules (applai.offers.earlier), and the window shows it. In the
real app; the window in Chromium."""

from datetime import date, datetime
from pathlib import Path
from typing import Any

import pytest
from copilot_choice_pages import PAGE, URL, copilot_application
from copilot_choice_pages import data_dir as data_dir  # fixture
from copilot_pages import NO_COMPANY, copilot
from extension_window import Seen, open_window
from pivoine_filling import IDENTITY, filling_client
from playwright.sync_api import Page
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.models import AgentRun, Application, Label, Offer, Triage

NOTION_SENT = "Candidature envoyée"


def _offer(
    engine: Engine,
    title: str,
    *,
    company: str = "Brightlake",
    state: str | None = None,
    notion_status: str | None = None,
    url: str | None = None,
    offer_state: str = "accepted",
    sent_on: date | None = None,
) -> int:
    """An offer of the old workflow (a Notion status), or one with an application in state."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=url or f"https://jobs.example.org/{title}",
            title=title,
            company=company,
            state="new" if notion_status else offer_state,
            origin="old_workflow" if notion_status else "applai",
            notion_status=notion_status,
            notion_sent_on=sent_on,
            updated_at=datetime(2026, 11, 1),
        )
        session.add(offer)
        session.flush()
        if state:
            session.add(Application(user_id=1, offer_id=offer.id, state=state))
        return offer.id


def _counts(engine: Engine) -> list[int]:
    with Session(engine) as session:
        return [
            session.scalar(select(func.count()).select_from(m)) or 0
            for m in (Offer, Application, Label)
        ]


def _preview(data_dir: Path, html: str = PAGE, **page: str) -> dict[str, Any]:
    with filling_client(data_dir) as client:
        body = {"url": URL, "html": html, **page}
        answer = client.post("/api/browser/copilot/preview", json=body)
    assert answer.status_code == 200
    return answer.json()


def test_one_application_sent_at_the_company_is_said_and_the_preview_creates_nothing(
    engine: Engine, data_dir: Path
):
    _offer(engine, "Data analyst", state="sent")
    before = _counts(engine)

    preview = _preview(data_dir)

    assert preview["earlier_application"] == {
        "company": "Brightlake",
        "title": "Data analyst",
        "status": "sent",
        "count": 1,
    }
    assert preview["offer_id"] is None and preview["refusal"] is None
    assert _counts(engine) == before


def test_applai_s_sends_refused_ones_included_and_notion_s_rows_are_counted(
    engine: Engine, data_dir: Path
):
    _offer(engine, "Data analyst", state="sent")
    _offer(engine, "Data steward", state="refused")
    _offer(engine, "Analyste", notion_status=NOTION_SENT)

    assert _preview(data_dir)["earlier_application"]["count"] == 3


def test_the_latest_one_is_told_by_the_day_notion_says_a_row_was_sent(
    engine: Engine, data_dir: Path
):
    # Both rows last changed on the same day: the second one's id would win.
    _offer(engine, "Data steward", notion_status=NOTION_SENT, sent_on=date(2026, 10, 20))
    _offer(engine, "Analyste", notion_status="Refus", sent_on=date(2026, 10, 5))

    assert _preview(data_dir)["earlier_application"]["title"] == "Data steward"


def test_a_known_offer_in_to_review_gets_its_card_s_answer(engine: Engine, data_dir: Path):
    _offer(engine, "Data analyst", state="sent")
    offer_id = _offer(engine, "Data engineer", url=URL, offer_state="triaged")
    with Session(engine) as session, session.begin():
        # Read today: the app's startup scan would otherwise fetch URL and may close the offer.
        session.get_one(Offer, offer_id).closed_checked_at = datetime(2026, 11, 20)
        run = AgentRun(
            user_id=1,
            offer_id=offer_id,
            agent="triage",
            model="claude-haiku-5-5",
            started_at=datetime(2026, 11, 20),
            duration_ms=1,
            outcome="ok",
        )
        session.add(run)
        session.flush()
        session.add(
            Triage(
                user_id=1,
                offer_id=offer_id,
                agent_run_id=run.id,
                score=80,
                tags={},
                about="",
                mission=[],
                pros=[],
                cons=[],
            )
        )

    preview = _preview(data_dir)
    with filling_client(data_dir) as client:
        [card] = client.get("/api/review", params={"view": "to_review"}).json()

    assert preview["offer_id"] == offer_id
    assert preview["earlier_application"] == card["earlier_application"]
    assert preview["earlier_application"]["count"] == 1


@pytest.mark.parametrize(
    ("state", "notion_status"),
    [("created", None), ("validated", None), ("dropped", None), (None, "À postuler")],
)
def test_an_application_not_sent_or_a_notion_row_with_another_status_is_not_counted(
    engine: Engine, data_dir: Path, state: str | None, notion_status: str | None
):
    _offer(engine, "Data analyst", state=state, notion_status=notion_status)

    assert _preview(data_dir)["earlier_application"] is None


@pytest.mark.parametrize("company", ["Northwind", "Brightlake Labs", "Groupe Brightlake Conseil"])
def test_another_company_even_sharing_a_word_gives_none(
    engine: Engine, data_dir: Path, company: str
):
    _offer(engine, "Data analyst", company=company, state="sent")

    assert _preview(data_dir)["earlier_application"] is None


def test_a_page_with_no_company_gives_none_until_the_offer_reader_found_it(
    engine: Engine, data_dir: Path
):
    _offer(engine, "Data analyst", state="sent")

    unread = _preview(data_dir, NO_COMPANY)
    scanned = _preview(data_dir, NO_COMPANY, title="Data engineer", company="Brightlake")

    assert unread["earlier_application"] is None
    assert scanned["earlier_application"]["count"] == 1


def test_a_long_earlier_title_wraps_in_the_window_and_its_html_shows_as_text(
    engine: Engine, data_dir: Path
):
    title = "<b>Data</b> " + "Ingénierie_des_données_" * 12
    copilot_application(engine, IDENTITY, None, url=f"{URL}-analyst", state="sent", title=title)

    def act(page: Page, seen: Seen) -> dict[str, Any]:
        line = page.locator(".earlier")
        line.wait_for()
        return {
            "said": line.inner_text(),
            "tags": line.locator("*").count(),
            "fits": page.evaluate("document.documentElement.scrollWidth <= innerWidth"),
            "inside": line.evaluate("(e) => e.scrollWidth <= e.clientWidth"),
        }

    with filling_client(data_dir) as client:
        done = open_window(client, act)

    assert done["said"] == f"Tu as déjà postulé chez Brightlake : « {title} »."
    assert (done["tags"], done["fits"], done["inside"]) == (0, True, True)


@pytest.mark.parametrize(("offer_url", "refused"), [(URL, "duplicate"), (None, "used")])
def test_the_same_offer_sent_or_a_full_quota_is_refused_as_the_click_is(
    engine: Engine, data_dir: Path, offer_url: str | None, refused: str
):
    if refused == "used":
        (data_dir / "company_limits.yaml").write_text(
            "- company: Brightlake\n  max: 1\n  days: 90\n"
        )
    _offer(engine, "Data engineer" if offer_url else "Data analyst", url=offer_url, state="sent")
    _offer(engine, "Analyste", notion_status=NOTION_SENT)

    preview = _preview(data_dir)
    with filling_client(data_dir) as client:
        click = copilot(client, url=URL, html=PAGE)

    assert click.status_code == 409 and refused in click.json()["detail"]
    assert preview["refusal"] == {"status": 409, "detail": click.json()["detail"]}
    # The offer itself is left out of the count.
    assert preview["earlier_application"]["count"] == (1 if offer_url else 2)
