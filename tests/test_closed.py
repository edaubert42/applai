"""Closed offers and offers breaking a profile rule leave the review (a scan, a startup)."""

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx2
import pytest
import yaml
from fastapi.testclient import TestClient
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.applications import board
from applai.form.review_form import read_review
from applai.models import Application, Offer, StateChange
from applai.offers.closed import due_in_browser
from applai.pipeline.scan import run_scan
from applai.watch.details import describe_offer, read_page
from applai.watch.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
SITE = "https://jobs.example.org/pivoine-analytics"
OPEN = "<main>Pivoine Analytics recrute un data engineer à Paris. Python, SQL.</main>"


def _posting(**fields: object) -> str:
    posting = {"@type": "JobPosting", "description": "Pivoine Analytics recrute.", **fields}
    return f'<script type="application/ld+json">{json.dumps(posting)}</script>'


def _says(sentence: str) -> str:
    return f"<main>Pivoine Analytics recrute un data engineer. {sentence}</main>"


class Network:
    def __init__(self) -> None:
        self.pages: dict[str, tuple[int, str]] = {}
        self.redirects: dict[str, str] = {}
        self.fetched: list[str] = []
        self.client = httpx2.Client(
            transport=httpx2.MockTransport(self._handle), follow_redirects=True
        )

    def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.fetched.append(str(request.url))
        if (target := self.redirects.get(str(request.url))) is not None:
            return httpx2.Response(302, headers={"Location": target})
        status, html = self.pages.get(str(request.url), (404, "absent"))
        return httpx2.Response(status, text=html, headers={"Content-Type": "text/html"})


@pytest.fixture
def network() -> Network:
    return Network()


@pytest.fixture
def data_dir(profiled_dir: Path) -> Path:
    return profiled_dir


def _offer(engine: Engine, slug: str, state: str = "triaged", **fields: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"{SITE}/{slug}", title="Data engineer", state=state,
                      company="Pivoine Analytics", **fields)  # fmt: skip
        session.add(offer)
        session.flush()
        return offer.id


def _scan(engine: Engine, tmp_path: Path, network: Network, now: datetime = NOON) -> list[str]:
    watch = Watch(http=network.client, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    return run_scan(engine, tmp_path, watch, clock=lambda: now).errors


def _state(engine: Engine, offer_id: int) -> tuple[str, str | None]:
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        return offer.state, offer.screened_rule


def _moves(engine: Engine, offer_id: int) -> int:
    with Session(engine) as session:
        return (
            session.scalar(
                select(func.count())
                .select_from(StateChange)
                .where(StateChange.offer_id == offer_id)
            )
            or 0
        )


def _set_max_years(tmp_path: Path, years: int) -> None:
    path = tmp_path / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["triage"]["max_years_required"] = years
    path.write_text(yaml.safe_dump(profile, allow_unicode=True, sort_keys=False), encoding="utf-8")


def test_a_triaged_offer_whose_page_has_a_valid_through_of_yesterday_is_set_aside(
    engine: Engine, tmp_path: Path, network: Network
):
    yesterday = datetime.now(UTC).date() - timedelta(days=1)
    today = datetime.now(UTC).date()
    network.pages[f"{SITE}/ended"] = (200, _posting(validThrough=yesterday.isoformat()))
    network.pages[f"{SITE}/ends-today"] = (200, _posting(validThrough=f"{today}T23:59:00"))
    ended, ends_today = _offer(engine, "ended"), _offer(engine, "ends-today")

    _scan(engine, tmp_path, network)

    assert _state(engine, ended) == ("screened_out", "closed")
    assert _state(engine, ends_today) == ("triaged", None)


@pytest.mark.parametrize("state", ["triaged", "later"])
def test_a_page_saying_it_no_longer_accepts_applications_sets_the_offer_aside(
    engine: Engine, tmp_path: Path, network: Network, state: str
):
    network.pages[f"{SITE}/closed"] = (200, _says("No longer accepting applications."))
    network.pages[f"{SITE}/open"] = (200, _says("Envoyez vos candidatures avant lundi."))
    closed = _offer(engine, "closed", state)
    still_open = _offer(engine, "open", state)

    _scan(engine, tmp_path, network)

    assert _state(engine, closed) == ("screened_out", "closed")
    assert _state(engine, still_open) == (state, None)


@pytest.mark.parametrize(
    "sentence",
    ["Cette offre a expiré.", "Offre expirée", "Poste pourvu : offre pourvue.",
     "Cette offre n\N{RIGHT SINGLE QUOTATION MARK}accepte plus de candidatures.",
     "Les candidatures ne sont pas acceptées pour le moment",
     "Les candidatures ne sont plus acceptées"],
)  # fmt: skip
def test_each_closed_marker_of_the_list_sets_the_offer_aside(
    engine: Engine, tmp_path: Path, network: Network, sentence: str
):
    network.pages[f"{SITE}/closed"] = (200, _says(sentence))
    closed = _offer(engine, "closed")

    _scan(engine, tmp_path, network)

    assert _state(engine, closed) == ("screened_out", "closed")


def test_read_page_of_a_linkedin_page_saying_applications_are_no_longer_accepted_is_closed():
    page = "<main>Data engineer. Les candidatures ne sont plus acceptées</main>"

    assert read_page(page).closed is True
    assert read_page(OPEN).closed is False


def test_a_page_gone_with_404_sets_the_offer_aside_without_a_page_error(
    engine: Engine, tmp_path: Path, network: Network
):
    gone = _offer(engine, "gone")  # the network serves nothing: 404

    errors = _scan(engine, tmp_path, network)

    assert _state(engine, gone) == ("screened_out", "closed")
    assert not any(f"Offer {gone}" in error for error in errors)
    with Session(engine) as session:
        assert session.get_one(Offer, gone).detail_error is None


def test_a_new_offer_whose_page_says_it_is_closed_never_reaches_triage(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[f"{SITE}/closed"] = (200, _says("Cette offre a expiré."))
    closed = _offer(engine, "closed", "new")

    _scan(engine, tmp_path, network)  # no model answer is scripted: a Triage run would fail

    assert _state(engine, closed) == ("screened_out", "closed")


def test_describe_offer_from_an_extension_page_applies_the_markers_too(
    engine: Engine, tmp_path: Path, network: Network
):
    offer_id = _offer(engine, "closed", "new")
    with Session(engine) as session:
        describe_offer(session, session.get_one(Offer, offer_id), tmp_path, network.client,
                       html=_says("Offre pourvue."))  # fmt: skip
        session.commit()

    assert _state(engine, offer_id) == ("screened_out", "closed")


def test_an_offer_is_read_once_in_24_hours(engine: Engine, tmp_path: Path, network: Network):
    network.pages[f"{SITE}/open"] = (200, OPEN)
    waiting = _offer(engine, "open")

    _scan(engine, tmp_path, network)
    _scan(engine, tmp_path, network, NOON + timedelta(hours=23))
    assert network.fetched == [f"{SITE}/open"]

    network.pages[f"{SITE}/open"] = (200, _says("Offre expirée."))
    _scan(engine, tmp_path, network, NOON + timedelta(hours=25))
    assert network.fetched == [f"{SITE}/open"] * 2
    assert _state(engine, waiting) == ("screened_out", "closed")


def test_a_triaged_hellowork_offer_is_not_read_over_http_and_is_listed_for_the_extension(
    engine: Engine, tmp_path: Path, network: Network
):
    url = "https://www.hellowork.com/fr-fr/emplois/4242.html"  # Cloudflare's challenge answers 403
    with Session(engine) as session, session.begin():
        session.add(
            Offer(user_id=1, url=url, title="Data engineer", state="triaged", company="Pivoine")
        )

    errors = _scan(engine, tmp_path, network)

    assert url not in network.fetched
    with Session(engine) as session:
        offer = session.scalars(select(Offer).where(Offer.url == url)).one()
        assert not any(f"Offer {offer.id}" in error for error in errors)
        assert (offer.state, offer.detail_error) == ("triaged", None)
        assert [o.id for o in due_in_browser(session, NOON.astimezone(UTC))] == [offer.id]


def test_a_failed_read_is_recorded_the_offer_stays_and_the_next_read_sets_it_aside_once(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[f"{SITE}/flaky"] = (500, "error")
    flaky = _offer(engine, "flaky")

    errors = _scan(engine, tmp_path, network)

    assert f"Offer {flaky}: its page was not read: the page answered HTTP 500." in errors
    assert _state(engine, flaky) == ("triaged", None)
    assert _moves(engine, flaky) == 0
    with Session(engine) as session:
        offer = session.get_one(Offer, flaky)
        assert offer.detail_error == "the page answered HTTP 500"
        assert offer.detail_failed_at is not None

    network.pages[f"{SITE}/flaky"] = (200, _says("Offre expirée."))
    assert _scan(engine, tmp_path, network, NOON + timedelta(minutes=5)) == [
        "Outlook is not set up: set APPLAI_MS_CLIENT_ID, then run applai mail login."
    ]
    assert _state(engine, flaky) == ("screened_out", "closed")
    assert _moves(engine, flaky) == 1
    with Session(engine) as session:
        assert session.get_one(Offer, flaky).detail_error is None

    fetched = len(network.fetched)
    _scan(engine, tmp_path, network, NOON + timedelta(days=2))  # read again: nothing happens
    assert len(network.fetched) == fetched
    assert _moves(engine, flaky) == 1


def test_an_application_keeps_its_state_and_its_card_says_the_offer_is_closed(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[f"{SITE}/accepted"] = (200, _says("No longer accepting applications."))
    offer_id = _offer(engine, "accepted", "accepted")
    with Session(engine) as session, session.begin():
        session.add(Application(user_id=1, offer_id=offer_id, state="drafted"))

    _scan(engine, tmp_path, network)

    assert _state(engine, offer_id) == ("accepted", None)
    with Session(engine) as session:
        application = session.scalars(select(Application)).one()
        assert application.state == "drafted"
        waiting = board(session, 1).waiting
        assert [(row.id, row.offer_closed) for row in waiting] == [(application.id, True)]
        assert read_review(session, 1, application.id, tmp_path).offer_closed is True
    fetched = len(network.fetched)
    _scan(engine, tmp_path, network, NOON + timedelta(days=2))  # found closed once: not read again
    assert len(network.fetched) == fetched


@pytest.mark.parametrize("final", ["sent", "dropped"])
def test_the_offer_of_a_sent_or_dropped_application_is_not_read(
    engine: Engine, tmp_path: Path, network: Network, final: str
):
    network.pages[f"{SITE}/done"] = (200, _says("Offre expirée."))
    offer_id = _offer(engine, "done", "accepted")
    with Session(engine) as session, session.begin():
        session.add(Application(user_id=1, offer_id=offer_id, state=final))

    _scan(engine, tmp_path, network)

    assert network.fetched == []


def test_a_rule_added_to_the_profile_reaches_the_offers_already_waiting(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[f"{SITE}/three"] = (200, OPEN)
    network.pages[f"{SITE}/one"] = (200, OPEN)
    three = _offer(engine, "three", years_required=3)
    one = _offer(engine, "one", "later", years_required=1)
    _scan(engine, tmp_path, network)
    assert _state(engine, three) == ("triaged", None)  # the profile allows 3 years

    _set_max_years(tmp_path, 2)
    _scan(engine, tmp_path, network)

    assert _state(engine, three) == ("screened_out", "years")
    assert _state(engine, one) == ("later", None)
    with Session(engine) as session:
        change = session.scalars(
            select(StateChange).where(StateChange.offer_id == three).order_by(StateChange.id.desc())
        ).first()
        assert change is not None and (change.from_state, change.actor) == ("triaged", "watch")


def test_at_startup_the_offers_waiting_are_screened_again(
    engine: Engine, tmp_path: Path, network: Network
):
    _set_max_years(tmp_path, 2)
    three = _offer(engine, "three", years_required=3)
    one = _offer(engine, "one", years_required=1)

    with TestClient(
        create_app(tmp_path, frontend_dir=tmp_path / "none"), base_url="http://127.0.0.1"
    ):
        pass

    assert _state(engine, three) == ("screened_out", "years")
    assert _state(engine, one) == ("triaged", None)


def test_a_profile_that_cannot_be_read_screens_nothing_and_the_next_scan_screens_again(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[f"{SITE}/three"] = (200, OPEN)
    three = _offer(engine, "three", years_required=3)
    good = (tmp_path / "profile.yaml").read_text(encoding="utf-8")
    (tmp_path / "profile.yaml").write_text("triage: [", encoding="utf-8")

    errors = _scan(engine, tmp_path, network)  # the scan says so, as it does today
    assert any(error.startswith("No offer was screened") for error in errors)
    assert _state(engine, three) == ("triaged", None)

    (tmp_path / "profile.yaml").write_text(good, encoding="utf-8")
    _set_max_years(tmp_path, 2)
    _scan(engine, tmp_path, network)

    assert _state(engine, three) == ("screened_out", "years")


LESJEUDIS = "https://lesjeudis.com/offers/0a1b2c3d-0000-4000-8000-000000000002"
LESJEUDIS_API = "https://api.lesjeudis.com/api/v1/offers/0a1b2c3d-0000-4000-8000-000000000002"
# Drawn by script: its HTML has neither a closed text nor a past validThrough.
LESJEUDIS_PAGE = _posting(validThrough="2999-01-01") + OPEN


def _lesjeudis_offer(engine: Engine, state: str = "triaged") -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=LESJEUDIS, title="Data engineer", state=state,
                      company="Brightlake")  # fmt: skip
        session.add(offer)
        session.flush()
        return offer.id


@pytest.mark.parametrize(
    ("status", "expected"),
    [("closed", ("screened_out", "closed")), ("active", ("triaged", None))],
)
def test_a_lesjeudis_offer_is_closed_when_its_api_says_so_whatever_its_page_says(
    engine: Engine, tmp_path: Path, network: Network, status: str, expected: tuple[str, str | None]
):
    network.pages[LESJEUDIS] = (200, LESJEUDIS_PAGE)
    network.pages[LESJEUDIS_API] = (200, json.dumps({"status": status, "apply_kind": "external"}))
    offer_id = _lesjeudis_offer(engine)

    _scan(engine, tmp_path, network)

    assert _state(engine, offer_id) == expected


def test_a_lesjeudis_api_answering_500_is_recorded_and_the_next_check_reads_it_once(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[LESJEUDIS] = (200, LESJEUDIS_PAGE)
    network.pages[LESJEUDIS_API] = (500, "error")
    offer_id = _lesjeudis_offer(engine)

    errors = _scan(engine, tmp_path, network)

    assert f"Offer {offer_id}: its page was not read: the page answered HTTP 500." in errors
    assert _state(engine, offer_id) == ("triaged", None)
    assert _moves(engine, offer_id) == 0
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        assert offer.detail_error == "the page answered HTTP 500"
        assert offer.closed_at is None

    network.pages[LESJEUDIS_API] = (200, json.dumps({"status": "closed"}))
    _scan(engine, tmp_path, network, NOON + timedelta(minutes=5))
    assert _state(engine, offer_id) == ("screened_out", "closed")
    assert _moves(engine, offer_id) == 1
    assert network.fetched.count(LESJEUDIS_API) == 2
    _scan(engine, tmp_path, network, NOON + timedelta(days=2))
    assert network.fetched.count(LESJEUDIS_API) == 2
    assert _moves(engine, offer_id) == 1


def test_a_lesjeudis_api_answering_404_closes_the_offer_as_a_removed_page_does(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[LESJEUDIS] = (200, LESJEUDIS_PAGE)  # the page still answers; the API says gone
    offer_id = _lesjeudis_offer(engine)

    errors = _scan(engine, tmp_path, network)

    assert _state(engine, offer_id) == ("screened_out", "closed")
    assert not any(f"Offer {offer_id}" in error for error in errors)
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).detail_error is None


@pytest.mark.parametrize("body", ["not json", "[]", "{}", '{"status": null}'])
def test_a_lesjeudis_api_without_a_status_is_an_error_not_a_closed_offer(
    engine: Engine, tmp_path: Path, network: Network, body: str
):
    network.pages[LESJEUDIS] = (200, LESJEUDIS_PAGE)
    network.pages[LESJEUDIS_API] = (200, body)
    offer_id = _lesjeudis_offer(engine)

    errors = _scan(engine, tmp_path, network)

    assert any(error.startswith(f"Offer {offer_id}: its page was not read") for error in errors)
    assert _state(engine, offer_id) == ("triaged", None)


def test_a_new_lesjeudis_offer_the_api_says_is_closed_never_reaches_triage(
    engine: Engine, tmp_path: Path, network: Network
):
    network.pages[LESJEUDIS] = (200, LESJEUDIS_PAGE)
    network.pages[LESJEUDIS_API] = (200, json.dumps({"status": "closed"}))
    offer_id = _lesjeudis_offer(engine, "new")

    _scan(engine, tmp_path, network)  # no model answer is scripted: a Triage run would fail

    assert _state(engine, offer_id) == ("screened_out", "closed")
    with Session(engine) as session:
        assert "Pivoine" in (session.get_one(Offer, offer_id).description or "")  # the page's


GREENHOUSE = "https://job-boards.greenhouse.io/northwind/jobs/123"
TEAMTAILOR = "https://northwind.teamtailor.com/jobs/7139919-senior-product-engineer"
OFFERS_LIST = "<main>Jobs at Northwind. Current Openings: Data engineer, Designer.</main>"
COMPANY_LISTS = [
    (GREENHOUSE, "https://job-boards.greenhouse.io/northwind?error=true"),
    (GREENHOUSE, "https://northwind.example.org/careers"),
]


def _ats_offer(engine: Engine, url: str, state: str) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title="Data engineer", state=state,
                      company="Northwind", source="search_ats")  # fmt: skip
        session.add(offer)
        session.flush()
        return offer.id


@pytest.mark.parametrize(("url", "list_url"), COMPANY_LISTS)
def test_a_new_ats_offer_redirected_to_its_companys_list_never_reaches_triage(
    engine: Engine, tmp_path: Path, network: Network, url: str, list_url: str
):
    network.redirects[url] = list_url
    network.pages[list_url] = (200, OFFERS_LIST)
    offer_id = _ats_offer(engine, url, "new")

    _scan(engine, tmp_path, network)  # no model answer is scripted: a Triage run would fail

    assert _state(engine, offer_id) == ("screened_out", "closed")


@pytest.mark.parametrize(("url", "list_url"), COMPANY_LISTS)
def test_a_triaged_ats_offer_now_redirected_to_its_companys_list_is_closed(
    engine: Engine, tmp_path: Path, network: Network, url: str, list_url: str
):
    network.redirects[url] = list_url
    network.pages[list_url] = (200, OFFERS_LIST)
    offer_id = _ats_offer(engine, url, "triaged")

    _scan(engine, tmp_path, network)

    assert _state(engine, offer_id) == ("screened_out", "closed")
    with Session(engine) as session:
        assert session.get_one(Offer, offer_id).closed_at is not None


def test_an_ats_offer_redirected_to_another_offer_of_the_same_ats_stays_open(
    engine: Engine, tmp_path: Path, network: Network
):
    renamed = "https://northwind.teamtailor.com/jobs/7139919-product-engineer"
    network.redirects[TEAMTAILOR] = renamed
    network.pages[renamed] = (200, OPEN)
    offer_id = _ats_offer(engine, TEAMTAILOR, "triaged")

    _scan(engine, tmp_path, network)

    assert _state(engine, offer_id) == ("triaged", None)


def test_an_offer_off_the_ats_redirected_to_a_list_stays_open(
    engine: Engine, tmp_path: Path, network: Network
):
    network.redirects[f"{SITE}/moved"] = "https://northwind.example.org/careers"
    network.pages["https://northwind.example.org/careers"] = (200, OPEN)
    offer_id = _offer(engine, "moved")

    _scan(engine, tmp_path, network)

    assert _state(engine, offer_id) == ("triaged", None)


def test_workables_page_saying_the_offer_is_no_longer_available_is_closed():
    page = "<main>Data engineer. Cette offre d'emploi n'est plus disponible.</main>"

    assert read_page(page).closed is True
