"""Form capture's first step: an accepted offer's application gets its form's URL. Real app."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote
from zoneinfo import ZoneInfo

import httpx2
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.database import open_database
from applai.models import Application, Offer, Scan
from applai.texts.capture import find_form
from applai.watch.google import direct_form
from applai.watch.scan import Watch

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
BOARD = "https://jobs.example.org/pivoine-analytics/data-engineer"
LEVER = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer"


@pytest.fixture
def pages() -> dict[str, str]:
    """The HTML each URL of the network answers; any other URL answers 404."""
    return {}


@pytest.fixture
def asked() -> list[str]:
    """The URLs applAI asks the network for."""
    return []


@pytest.fixture
def redirects() -> dict[str, str]:
    """The URL each URL of the network redirects to; a URL not in pages answers 404."""
    return {}


@pytest.fixture
def timeouts() -> set[str]:
    """The URLs of the network that never answer."""
    return set()


@pytest.fixture
def meanwhile() -> dict[str, Callable[[], object]]:
    """What happens while each URL of the network is read, before it answers."""
    return {}


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():  # today's scan is done: none at startup
        done = datetime(2026, 11, 20, 7, 31)
        session.add(Scan(user_id=1, by_hand=False, started_at=done, finished_at=done, errors=[]))
    yield engine
    engine.dispose()


@pytest.fixture
def client(
    tmp_path: Path,
    engine: Engine,
    pages: dict[str, str],
    asked: list[str],
    redirects: dict[str, str],
    timeouts: set[str],
    meanwhile: dict[str, Callable[[], object]],
) -> Iterator[TestClient]:
    def serve(request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        asked.append(url)
        if url in meanwhile:
            meanwhile[url]()
        if url in timeouts:
            raise httpx2.ReadTimeout("no answer", request=request)
        if url in redirects:
            return httpx2.Response(302, headers={"Location": redirects[url]})
        html = pages.get(url)
        return httpx2.Response(404) if html is None else httpx2.Response(200, text=html)

    (tmp_path / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    http = httpx2.Client(transport=httpx2.MockTransport(serve), follow_redirects=True)
    watch = Watch(http=http, runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _accept(
    engine: Engine, client: TestClient, url: str, source: str | None = None, *,
    title: str = "Data engineer", company: str = "Pivoine Analytics", search: bool = False,
) -> int:  # fmt: skip
    """Accept an offer of the fictional Pivoine Analytics at url; return its application's id.

    Without search, an offer from a board finds no form on Google Jobs (a failed read): its form
    is then found from its own page."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title=title, company=company, state="later",
                      source=source)  # fmt: skip
        session.add(offer)
        session.flush()
        offer_id = offer.id
    response = client.post(f"/api/offers/{offer_id}/decision", json={"decision": "interested"})
    assert response.status_code == 201
    with Session(engine) as session:
        application_id = session.scalars(
            select(Application.id).where(Application.offer_id == offer_id)
        ).one()
    if not search and _application(engine, application_id).form_url_error == "google_waiting":
        assert _fail(client, application_id, {}) == 204
    return application_id


def _application(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def test_a_board_page_linking_to_lever_gives_its_application_that_url(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    pages[BOARD] = (
        '<a href="/pivoine-analytics">Pivoine Analytics</a><a href="https://www.lever.co/">Lever</a>'
        f'<a href="/apply">Postuler</a><p>Ou sur le site : <a href="{LEVER}">ici</a></p>'
    )

    application = _application(engine, _accept(engine, client, BOARD))

    assert (application.form_url, application.form_url_error) == (LEVER, None)
    assert application.state == "created"


def test_an_offer_already_on_an_ats_is_its_own_form_without_a_request(
    engine: Engine, client: TestClient, asked: list[str]
):
    ashby = "https://jobs.ashbyhq.com/pivoine-analytics/7c1d-data-engineer"

    application = _application(engine, _accept(engine, client, ashby))

    assert (application.form_url, application.form_url_error, asked) == (ashby, None, [])


def test_a_page_s_apply_link_is_the_form_and_a_page_without_one_is_an_error(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    pages[BOARD] = '<a href="/about">À propos</a><a href="candidature?id=12"> Postuler </a>'
    pages[BOARD + "-2"] = '<main><p>Data engineer</p><a href="/about">À propos</a></main>'

    with_link = _application(engine, _accept(engine, client, BOARD))
    without = _application(engine, _accept(engine, client, BOARD + "-2"))

    assert with_link.form_url == "https://jobs.example.org/pivoine-analytics/candidature?id=12"
    assert with_link.form_url_error is None
    assert without.form_url is None
    assert without.form_url_error == "page_no_form"


WORKDAY_JOB = "https://ormeau.wd3.myworkdayjobs.com/fr-FR/careers/job/Lyon/Data-engineer_R-0042"
WORKDAY_SITE = "https://wd3.myworkdaysite.com/recruiting/ormeau/careers/job/Lyon/Data_R-0043"


@pytest.mark.parametrize(
    ("url", "form"),
    [
        (WORKDAY_JOB, WORKDAY_JOB),
        (f"{WORKDAY_JOB}/", WORKDAY_JOB),
        (f"{WORKDAY_JOB}/apply", WORKDAY_JOB),
        (f"{WORKDAY_JOB}/apply/autofillWithResume?source=LinkedIn#top", WORKDAY_JOB),
        (f"{WORKDAY_SITE}/apply/applyManually", WORKDAY_SITE),
    ],
)
def test_a_workday_offer_s_form_is_its_apply_manually_url_without_a_request(
    engine: Engine, client: TestClient, asked: list[str], url: str, form: str
):
    application = _application(engine, _accept(engine, client, url))

    # Opened there, the form needs no click on « Postuler », and its tab's URL is this one.
    assert application.form_url == f"{form}/apply/applyManually"
    assert (application.form_url_error, asked) == (None, [])


def test_a_board_page_linking_to_workday_gives_its_apply_manually_url(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    pages[BOARD] = f'<a href="{WORKDAY_JOB}/apply">Postuler</a>'

    application = _application(engine, _accept(engine, client, BOARD))

    assert application.form_url == f"{WORKDAY_JOB}/apply/applyManually"


@pytest.mark.parametrize(
    ("url", "source"),
    [
        ("https://www.google.com/search?q=data+engineer+pivoine", "alert_google"),
    ],
)
def test_an_offer_not_read_over_http_asks_to_paste_the_form_s_url_without_a_request(
    engine: Engine, client: TestClient, asked: list[str], url: str, source: str | None
):
    application = _application(engine, _accept(engine, client, url, source))

    assert application.form_url is None
    assert application.form_url_error == "page_not_ours"
    assert asked == []


EMPLOYER_PAGE = "https://careers.pivoine-analytics.example/jobs/data-engineer"  # not searched


def _offer_and_application(engine: Engine, url: str) -> int:
    """An accepted offer at url, without the form finder: return its application's id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title="Data engineer", company="Pivoine Analytics",
                      state="interested")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="created")
        session.add(application)
        session.flush()
        return application.id


def _finding_with(engine: Engine, failure: Exception, application_id: int, meanwhile: str | None):
    """Run find_form on a network that fails with failure, after the candidate pasted meanwhile."""

    def fail(request: httpx2.Request) -> httpx2.Response:
        if meanwhile is not None:
            with Session(engine) as session, session.begin():
                session.get_one(Application, application_id).form_url = meanwhile
        raise failure

    find_form(engine, application_id, httpx2.Client(transport=httpx2.MockTransport(fail)))


@pytest.mark.parametrize(
    ("failure", "named"),
    [
        (httpx2.ConnectTimeout("timed out"), "ConnectTimeout"),
        (ValueError("not a page"), "ValueError"),
    ],
)
def test_a_page_that_fails_to_be_read_leaves_the_failure_and_the_paste_hint(
    engine: Engine, failure: Exception, named: str
):
    application_id = _offer_and_application(engine, EMPLOYER_PAGE)

    _finding_with(engine, failure, application_id, meanwhile=None)

    application = _application(engine, application_id)
    assert application.form_url is None
    # only the type: a message may hold a secret
    assert application.form_url_error == f"page_not_read:{named}"


def test_a_url_pasted_while_the_page_failed_to_be_read_is_kept(engine: Engine):
    application_id = _offer_and_application(engine, EMPLOYER_PAGE)

    _finding_with(engine, ValueError("not a page"), application_id, meanwhile=LEVER)

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (LEVER, None)


def _row(client: TestClient) -> dict[str, Any]:
    [row] = client.get("/api/applications").json()["in_progress"]
    return row


def test_a_pasted_http_url_is_recorded_and_clears_the_error_another_scheme_is_refused(
    engine: Engine, client: TestClient
):
    application_id = _accept(engine, client, BOARD)  # its page answers 404: an error
    assert _row(client)["form_url_error"]
    path = f"/api/applications/{application_id}/form-url"

    for url in ("javascript:alert(1)", "ftp://jobs.example.org/form", "https://"):
        assert client.put(path, json={"url": url}).status_code == 422
    assert _row(client)["form_url"] is None
    response = client.put(path, json={"url": LEVER})

    assert response.status_code == 200
    assert (_row(client)["form_url"], _row(client)["form_url_error"]) == (LEVER, None)
    assert client.put("/api/applications/999/form-url", json={"url": LEVER}).status_code == 404


def test_an_offer_declined_as_already_applied_starts_no_capture_and_gives_the_extension_nothing(
    tmp_path: Path, engine: Engine, client: TestClient, pages: dict[str, str], asked: list[str]
):
    extension_id = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
    (tmp_path / "settings.yaml").write_text(f"extension_id: {extension_id}\n")
    pages[BOARD] = f'<a href="{LEVER}">Postuler</a>'
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=BOARD, title="Data engineer", company="Pivoine Analytics",
                      state="later")  # fmt: skip
        session.add(offer)
        session.flush()
        offer_id = offer.id
    decline = {"decision": "not_interested", "reasons": ["already_applied"]}

    assert client.post(f"/api/offers/{offer_id}/decision", json=decline).status_code == 201

    with Session(engine) as session:
        application = session.scalars(select(Application)).one()
        assert (application.state, application.form_url, application.form_url_error) == (
            "sent", None, None,
        )  # fmt: skip
    assert asked == []
    extension = {"Origin": f"chrome-extension://{extension_id}"}
    for queue in ("locks", "sends"):
        answer = client.get(f"/api/browser/{queue}", headers=extension)
        assert (queue, answer.status_code, answer.json()) == (queue, 200, [])


LINKEDIN = "https://www.linkedin.com/jobs/view/4100000000"
ASHBY = "https://jobs.ashbyhq.com/pivoine-analytics/7c1d-data-engineer"
EXTENSION = {"Origin": "chrome-extension://kfbcmpgnoaljdhiekfbcmpgnoaljdhie"}


def _go(url: str) -> str:
    """LinkedIn's redirect link to url, as its job page writes it."""
    return f"https://www.linkedin.com/safety/go/?url={quote(url, safe='')}&trk=public_jobs_apply"


def _apply(url: str, label: str = "Apply") -> str:
    return f'<a href="{_go(url)}">{label}</a>'


def _linkedin(engine: Engine, client: TestClient, tmp_path: Path) -> int:
    (tmp_path / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    return _accept(engine, client, LINKEDIN, "alert_linkedin")


def _listed(client: TestClient) -> list[dict[str, Any]]:
    answer = client.get("/api/browser/apply-links", headers=EXTENSION)
    assert answer.status_code == 200
    return answer.json()


def _post(client: TestClient, application_id: int, html: str) -> int:
    path = f"/api/browser/apply-links/{application_id}"
    return client.post(path, json={"html": html}, headers=EXTENSION).status_code


def _fail(client: TestClient, application_id: int, body: dict[str, Any]) -> int:
    path = f"/api/browser/apply-links/{application_id}/failure"
    return client.post(path, json=body, headers=EXTENSION).status_code


def test_an_accepted_linkedin_offer_is_listed_for_the_extension_and_no_request_is_made(
    engine: Engine, client: TestClient, asked: list[str], tmp_path: Path
):
    application_id = _linkedin(engine, client, tmp_path)

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "linkedin_waiting")
    assert _listed(client) == [{"application_id": application_id, "url": LINKEDIN}]
    assert asked == []


def test_the_postuler_link_of_the_page_is_the_form_with_its_tracking_dropped(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _linkedin(engine, client, tmp_path)
    tracked = ASHBY + "?utm_source=linkedin&ref=a%20b&utm_medium=x#top"
    page = (
        _apply("https://other.example.org/x", "Enregistrer")
        + '<a href="https://www.linkedin.com/company/pivoine-analytics">Postuler</a>'
        + _apply(tracked, "<span>Postuler sur le site de l'entreprise</span>")
    )

    assert _post(client, application_id, page) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (ASHBY + "?ref=a%20b#top", None)
    assert application.state == "created"
    assert _listed(client) == []


def test_the_apply_link_of_a_workday_job_goes_through_the_workday_rule(
    engine: Engine, client: TestClient, tmp_path: Path
):
    job = "https://pivoine.wd3.myworkdayjobs.com/fr-FR/careers/job/Paris/Data-engineer_R-1"
    application_id = _linkedin(engine, client, tmp_path)

    assert _post(client, application_id, _apply(job + "/apply")) == 204

    assert _application(engine, application_id).form_url == f"{job}/apply/applyManually"


@pytest.mark.parametrize(
    "page",
    [
        '<button aria-label="Candidature simplifiée">Candidature simplifiée</button>',
        f'<a href="{LINKEDIN}">Postuler</a>',  # not a safety/go link
        '<a href="https://www.linkedin.com/safety/go/?trk=x">Postuler</a>',  # no url
        '<a href="https://www.linkedin.com/safety/go/?url=javascript%3Aalert(1)">Postuler</a>',
        _apply("https://other.example.org/x", "Enregistrer"),  # not a Postuler link
        "",
    ],
)
def test_a_page_without_a_postuler_link_records_an_error_and_is_not_fetched_again(
    engine: Engine, client: TestClient, tmp_path: Path, page: str
):
    application_id = _linkedin(engine, client, tmp_path)

    assert _post(client, application_id, page) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "linkedin_no_link")
    assert application.state == "created"
    assert _listed(client) == []
    assert _post(client, application_id, _apply(ASHBY)) == 409  # one fetch, never repeated
    assert _application(engine, application_id).form_url is None
    path = f"/api/applications/{application_id}/form-url"
    assert client.put(path, json={"url": LEVER}).status_code == 200  # the candidate can paste


@pytest.mark.parametrize(
    ("body", "error"),
    [({"status": 403}, "page_http:403"), ({}, "page_not_read:NotFetched")],
)
def test_a_page_the_extension_failed_to_fetch_is_recorded_and_not_asked_for_again(
    engine: Engine, client: TestClient, tmp_path: Path, body: dict[str, Any], error: str
):
    application_id = _linkedin(engine, client, tmp_path)

    assert _fail(client, application_id, body) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, error)
    assert application.state == "created"
    assert _listed(client) == []
    assert _fail(client, application_id, body) == 409
    assert _post(client, application_id, _apply(ASHBY)) == 409
    assert _application(engine, application_id).form_url is None


def test_a_url_pasted_while_the_page_was_fetched_is_kept(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _linkedin(engine, client, tmp_path)
    other = _accept(engine, client, LINKEDIN + "1", "alert_linkedin")
    for id_ in (application_id, other):
        path = f"/api/applications/{id_}/form-url"
        assert client.put(path, json={"url": LEVER}).status_code == 200
    assert _listed(client) == []

    assert _post(client, application_id, _apply(ASHBY)) == 409
    assert _fail(client, other, {"status": 500}) == 409

    for id_ in (application_id, other):
        application = _application(engine, id_)
        assert (application.form_url, application.form_url_error) == (LEVER, None)


def test_only_a_linkedin_application_waiting_for_its_page_takes_one_and_only_the_extension(
    engine: Engine, client: TestClient, tmp_path: Path
):
    waiting = _linkedin(engine, client, tmp_path)
    board = _accept(engine, client, BOARD)  # its page answers 404: an error, not LinkedIn's
    html = {"html": _apply(ASHBY)}

    assert _post(client, board, html["html"]) == 409
    assert _post(client, 999, html["html"]) == 404
    foreign = {"Origin": "https://evil.example.org"}
    path = f"/api/browser/apply-links/{waiting}"
    assert client.get("/api/browser/apply-links", headers=foreign).status_code == 403
    assert client.post(path, json=html, headers=foreign).status_code == 403
    assert client.post(f"{path}/failure", json={}, headers=foreign).status_code == 403
    assert _application(engine, waiting).form_url_error == "linkedin_waiting"


def test_a_linkedin_page_saying_the_offer_is_closed_closes_the_offer_and_gives_no_form(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _linkedin(engine, client, tmp_path)
    page = "<main>Data engineer. Pivoine Analytics n'accepte plus de candidatures.</main>"

    assert _post(client, application_id, page + _apply(ASHBY)) == 204

    application = _application(engine, application_id)
    assert (application.state, application.form_url) == ("created", None)
    with Session(engine) as session:
        offer = session.get_one(Offer, application.offer_id)
        assert offer.state == "accepted"
        assert offer.closed_at == NOON.astimezone(UTC).replace(tzinfo=None)
    assert _listed(client) == []  # its page is not asked again


JOBTEASER = "https://ecole-des-tilleuls.jobteaser.com/fr/job-offers/4521-data-engineer"
GREENHOUSE = "https://boards.greenhouse.io/pivoine-analytics/jobs/4001234"
CAREERS = "https://careers.brightlake.example/job/123"
BRIGHTLAKE_LINK = f'<a href="{CAREERS}">Postuler</a>'


def _jobteaser(engine: Engine, client: TestClient, tmp_path: Path) -> int:
    (tmp_path / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    return _accept(engine, client, JOBTEASER, "alert_jobteaser")


def _offer_page(link: str) -> str:
    """A saved fictional JobTeaser offer page: links of its own site, then the apply link."""
    return (
        '<a href="/fr/users/sign_in">Postuler plus tard</a>'  # its own site: no form
        '<a href="/fr/companies/pivoine-analytics">Pivoine Analytics</a>' + link
    )


def test_an_accepted_jobteaser_offer_waits_for_its_page_and_no_request_is_made(
    engine: Engine, client: TestClient, asked: list[str], tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "jobteaser_waiting")
    assert _listed(client) == [{"application_id": application_id, "url": JOBTEASER}]
    assert asked == []


def test_a_jobteaser_postuler_link_to_an_ats_is_the_form(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)
    link = f'<a href="{GREENHOUSE}">Postuler</a>'

    assert _post(client, application_id, _offer_page(link)) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (GREENHOUSE, None)
    assert application.state == "created"
    assert _listed(client) == []


def test_a_jobteaser_postuler_link_to_a_workday_job_goes_through_the_workday_rule(
    engine: Engine, client: TestClient, tmp_path: Path
):
    job = "https://pivoine.wd3.myworkdayjobs.com/fr-FR/careers/job/Paris/Data-engineer_R-1"
    application_id = _jobteaser(engine, client, tmp_path)

    assert _post(client, application_id, _offer_page(f'<a href="{job}/apply">Apply</a>')) == 204

    assert _application(engine, application_id).form_url == f"{job}/apply/applyManually"


def test_a_jobteaser_postuler_link_to_a_careers_site_is_the_form_s_url(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)

    assert _post(client, application_id, _offer_page(f'<a href="{CAREERS}"> Postuler </a>')) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (CAREERS, None)
    assert application.state == "created"


@pytest.mark.parametrize(
    "page",
    [
        _offer_page(""),  # an offer closed: no apply link
        _offer_page('<a href="mailto:jobs@example.org">Postuler</a>'),
        _offer_page('<a href="javascript:void(0)">Postuler</a>'),
        _offer_page(f'<a href="{CAREERS}">Enregistrer</a>'),  # not a Postuler link
        "",
    ],
)
def test_a_jobteaser_page_without_a_postuler_link_records_an_error_and_pasting_works(
    engine: Engine, client: TestClient, tmp_path: Path, page: str
):
    application_id = _jobteaser(engine, client, tmp_path)

    assert _post(client, application_id, page) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "jobteaser_no_link")
    assert application.state == "created"
    assert _listed(client) == []
    assert _post(client, application_id, _offer_page(BRIGHTLAKE_LINK)) == 409
    assert _application(engine, application_id).form_url is None
    path = f"/api/applications/{application_id}/form-url"
    assert client.put(path, json={"url": LEVER}).status_code == 200


BUTTON = '<button data-testid="jobs-apply_external_candidacy">Postuler</button>'  # no href
EXTERN = "https://careers.brightlake.example/jobs/123/login?mode=job\\u0026iis=Job+Board"


def _next_data(extern: str) -> str:
    """A Next.js page's data script: the offer as an escaped JSON string."""
    start = r'<script>self.__next_f.push([1,"{\"title\":\"Data engineer\",'
    return start + extern + '}"])</script>'


def test_a_jobteaser_postuler_button_without_link_takes_the_page_s_extern_url(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)
    page = _offer_page(BUTTON) + _next_data(r"\"externUrl\":\"" + EXTERN + r"\"")

    assert _post(client, application_id, page) == 204

    application = _application(engine, application_id)
    form_url = "https://careers.brightlake.example/jobs/123/login?mode=job&iis=Job+Board"
    assert (application.form_url, application.form_url_error) == (form_url, None)
    assert application.state == "created"


@pytest.mark.parametrize(
    "data",
    [
        _next_data(r"\"externUrl\":null"),
        _next_data(r"\"other\":1"),  # no externUrl
        _next_data(r"\"externUrl\":\"\""),
        _next_data(r"\"externUrl\":\"mailto:jobs@example.org\""),
        _next_data(r"\"externUrl\":\"javascript:void(0)\""),
        _next_data(r"\"externUrl\":\"https://ecole-des-tilleuls.jobteaser.com/fr/x\""),
        _next_data(r"\"externUrl\":\"https://bad\uZZZZ\""),  # not a JSON string
        r"<p>\"externUrl\":\"" + CAREERS + r"\"</p>",  # not in a self.__next_f.push script
    ],
)
def test_a_jobteaser_button_without_a_usable_extern_url_records_an_error_and_pasting_works(
    engine: Engine, client: TestClient, tmp_path: Path, data: str
):
    application_id = _jobteaser(engine, client, tmp_path)

    assert _post(client, application_id, _offer_page(BUTTON) + data) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "jobteaser_no_link")
    path = f"/api/applications/{application_id}/form-url"
    assert client.put(path, json={"url": LEVER}).status_code == 200


def test_a_jobteaser_postuler_link_wins_over_the_page_s_extern_url(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)
    page = _offer_page(BRIGHTLAKE_LINK) + _next_data(r"\"externUrl\":\"" + GREENHOUSE + r"\"")

    assert _post(client, application_id, page) == 204

    assert _application(engine, application_id).form_url == CAREERS


def test_a_jobteaser_page_the_extension_failed_to_fetch_is_recorded_and_asked_once(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)

    assert _fail(client, application_id, {"status": 500}) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "page_http:500")
    assert application.state == "created"
    assert _listed(client) == []  # one answer, even a failure, ends the wait (as LinkedIn's)
    assert _fail(client, application_id, {"status": 500}) == 409
    assert _post(client, application_id, _offer_page(BRIGHTLAKE_LINK)) == 409
    assert _application(engine, application_id).form_url is None
    path = f"/api/applications/{application_id}/form-url"
    assert client.put(path, json={"url": LEVER}).status_code == 200


def test_a_url_pasted_while_the_jobteaser_page_was_fetched_is_kept(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)
    path = f"/api/applications/{application_id}/form-url"
    assert client.put(path, json={"url": LEVER}).status_code == 200

    assert _post(client, application_id, _offer_page(BRIGHTLAKE_LINK)) == 409

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (LEVER, None)


GO = "https://go.example.org/x"
OUTSIDE = CAREERS


def _form_url(engine: Engine, application_id: int) -> tuple[str | None, str | None]:
    application = _application(engine, application_id)
    return application.form_url, application.form_url_error


def _paste(client: TestClient, application_id: int, url: str) -> httpx2.Response:
    return client.put(f"/api/applications/{application_id}/form-url", json={"url": url})


def test_a_pasted_url_that_redirects_to_greenhouse_is_stored_as_it(
    engine: Engine, client: TestClient, tmp_path: Path, pages: dict[str, str],
    redirects: dict[str, str],
):  # fmt: skip
    (tmp_path / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    application_id = _accept(engine, client, BOARD)
    redirects[GO], pages[GREENHOUSE] = GREENHOUSE, "<html></html>"

    response = _paste(client, application_id, GO)

    assert response.status_code == 200
    assert response.json() == {"form_url": GREENHOUSE, "form_url_error": None}
    assert _form_url(engine, application_id) == (GREENHOUSE, None)


def test_a_url_redirecting_outside_the_extension_list_is_stored_as_the_final_url_the_failure_names(
    engine: Engine, client: TestClient, tmp_path: Path, pages: dict[str, str],
    redirects: dict[str, str],
):  # fmt: skip
    (tmp_path / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    application_id = _accept(engine, client, BOARD)
    redirects[GO], pages[OUTSIDE] = OUTSIDE, "<html></html>"
    assert _paste(client, application_id, GO).status_code == 200

    assert _form_url(engine, application_id) == (OUTSIDE, None)
    assert _row(client)["form_url"] == OUTSIDE  # the page words the host of this URL


def test_a_redirect_that_times_out_stores_the_url_as_pasted_and_asks_it_once(
    engine: Engine, client: TestClient, tmp_path: Path, timeouts: set[str], asked: list[str]
):
    (tmp_path / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    application_id = _accept(engine, client, BOARD)
    timeouts.add(GO)

    response = _paste(client, application_id, GO)

    assert (response.status_code, response.json()["form_url"]) == (200, GO)
    assert _form_url(engine, application_id) == (GO, None)
    assert asked.count(GO) == 1  # nothing asked twice


def test_a_pasted_url_the_site_answers_with_an_error_is_stored_as_pasted(
    engine: Engine, client: TestClient
):
    application_id = _accept(engine, client, BOARD)  # GO answers 404

    assert _paste(client, application_id, GO).status_code == 200
    assert _form_url(engine, application_id) == (GO, None)


def test_a_form_found_on_a_page_that_redirects_is_stored_as_the_final_url(
    engine: Engine, client: TestClient, pages: dict[str, str], redirects: dict[str, str]
):
    pages[BOARD] = f'<a href="{GO}">Postuler</a>'
    redirects[GO], pages[GREENHOUSE] = GREENHOUSE, "<html></html>"

    application_id = _accept(engine, client, BOARD)

    assert _form_url(engine, application_id) == (GREENHOUSE, None)


def test_a_form_found_whose_redirect_times_out_is_stored_as_found(
    engine: Engine, client: TestClient, pages: dict[str, str], timeouts: set[str]
):
    pages[BOARD] = f'<a href="{GO}">Postuler</a>'
    timeouts.add(GO)

    application_id = _accept(engine, client, BOARD)

    assert _form_url(engine, application_id) == (GO, None)


def test_a_linkedin_apply_link_that_redirects_is_stored_as_the_final_url(
    engine: Engine, client: TestClient, tmp_path: Path, pages: dict[str, str],
    redirects: dict[str, str],
):  # fmt: skip
    application_id = _linkedin(engine, client, tmp_path)
    redirects[GO], pages[GREENHOUSE] = GREENHOUSE, "<html></html>"

    assert _post(client, application_id, _apply(GO)) == 204

    assert _form_url(engine, application_id) == (GREENHOUSE, None)


WTTJ_JOB = "https://www.welcometothejungle.com/fr/companies/brindille-logistique/jobs/chef-de-quai"


def test_a_welcome_to_the_jungle_apply_page_is_its_own_form(
    engine: Engine, client: TestClient, asked: list[str]
):
    url = f"{WTTJ_JOB}/apply"

    application = _application(engine, _accept(engine, client, url))

    assert (application.form_url, application.form_url_error, asked) == (url, None, [])
    assert _listed(client) == []


def _wttj(engine: Engine, client: TestClient, tmp_path: Path) -> int:
    (tmp_path / "settings.yaml").write_text("extension_id: kfbcmpgnoaljdhiekfbcmpgnoaljdhie\n")
    return _accept(engine, client, WTTJ_JOB, "alert_wttj")


def _wttj_page(apply_url: str | None, button: str = "") -> str:
    """A saved fictional Welcome to the Jungle job page: its data script holds the job as an
    escaped JSON string, and the header's apply button follows."""
    value = "null" if apply_url is None else r"\"" + apply_url + r"\""
    data = r'<script>self.__next_f.push([1,"{\"job\":{\"name\":\"Chef de quai\",\"apply_url\":'
    return data + value + r'}}"])</script>' + button


def _wttj_button(href: str) -> str:
    return f'<a data-testid="job_header-button-apply" href="{href}"><span>Postuler</span></a>'


def test_an_accepted_welcome_to_the_jungle_job_page_waits_for_the_extension_and_no_request_is_made(
    engine: Engine, client: TestClient, asked: list[str], tmp_path: Path
):
    application_id = _wttj(engine, client, tmp_path)

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "wttj_waiting")
    assert _listed(client) == [{"application_id": application_id, "url": WTTJ_JOB}]
    assert asked == []


def test_a_welcome_to_the_jungle_apply_url_leaving_the_site_is_the_form(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _wttj(engine, client, tmp_path)

    assert _post(client, application_id, _wttj_page(LEVER)) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (LEVER, None)
    assert application.state == "created"
    assert _listed(client) == []


def test_a_welcome_to_the_jungle_apply_button_leaving_the_site_is_the_form(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _wttj(engine, client, tmp_path)
    page = _wttj_page(None, _wttj_button("/fr/companies/x/jobs/y") + _wttj_button(GREENHOUSE))

    assert _post(client, application_id, page) == 204

    assert _form_url(engine, application_id) == (GREENHOUSE, None)


def test_a_welcome_to_the_jungle_apply_url_that_redirects_is_stored_as_the_final_url(
    engine: Engine, client: TestClient, tmp_path: Path, pages: dict[str, str],
    redirects: dict[str, str],
):  # fmt: skip
    application_id = _wttj(engine, client, tmp_path)
    redirects[GO], pages[GREENHOUSE] = GREENHOUSE, "<html></html>"

    assert _post(client, application_id, _wttj_page(GO)) == 204

    assert _form_url(engine, application_id) == (GREENHOUSE, None)


@pytest.mark.parametrize(
    "page",
    [
        _wttj_page(None),
        _wttj_page(None, f'<a href="{LEVER}">Postuler</a>' + f"<p>{ASHBY}</p>"),  # not its button
        _wttj_page(None, _wttj_button("/fr/companies/x/jobs/y")),  # a link on its own site
        _wttj_page(WTTJ_JOB + "/apply"),
        "",
    ],
)
def test_a_welcome_to_the_jungle_page_without_an_apply_url_leaving_the_site_has_its_apply_page(
    engine: Engine, client: TestClient, tmp_path: Path, page: str
):
    application_id = _wttj(engine, client, tmp_path)

    assert _post(client, application_id, page) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (f"{WTTJ_JOB}/apply", None)
    assert application.state == "created"
    assert _listed(client) == []


def test_a_welcome_to_the_jungle_page_the_extension_failed_to_fetch_is_recorded_and_asked_once(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _wttj(engine, client, tmp_path)

    assert _fail(client, application_id, {"status": 403}) == 204

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "page_http:403")
    assert application.state == "created"
    assert _listed(client) == []
    assert _fail(client, application_id, {"status": 403}) == 409
    assert _post(client, application_id, _wttj_page(LEVER)) == 409  # nothing recorded twice
    assert _application(engine, application_id).form_url is None
    assert _paste(client, application_id, LEVER).status_code == 200


def test_a_welcome_to_the_jungle_page_saying_the_offer_is_closed_gives_no_form(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _wttj(engine, client, tmp_path)
    page = "<main>Chef de quai. Cette offre a expiré.</main>" + _wttj_page(LEVER)

    assert _post(client, application_id, page) == 204

    application = _application(engine, application_id)
    assert (application.state, application.form_url) == ("created", None)
    with Session(engine) as session:
        assert session.get_one(Offer, application.offer_id).closed_at is not None
    assert _listed(client) == []


def test_a_url_pasted_while_the_welcome_to_the_jungle_page_was_fetched_is_kept(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _wttj(engine, client, tmp_path)
    assert _paste(client, application_id, ASHBY).status_code == 200

    assert _post(client, application_id, _wttj_page(LEVER)) == 409

    assert _form_url(engine, application_id) == (ASHBY, None)


def test_a_linkedin_apply_link_landing_on_a_welcome_to_the_jungle_offer_is_stored_as_its_apply_page(
    engine: Engine, client: TestClient, tmp_path: Path, pages: dict[str, str],
    redirects: dict[str, str],
):  # fmt: skip
    application_id = _linkedin(engine, client, tmp_path)
    redirects[GO], pages[WTTJ_JOB] = WTTJ_JOB, "<html></html>"

    assert _post(client, application_id, _apply(GO)) == 204

    assert _form_url(engine, application_id) == (f"{WTTJ_JOB}/apply", None)


@pytest.mark.parametrize("landing", [f"{WTTJ_JOB}/apply", f"{WTTJ_JOB}/apply/"])
def test_a_pasted_url_landing_on_a_welcome_to_the_jungle_apply_page_is_kept(
    engine: Engine, client: TestClient, pages: dict[str, str], redirects: dict[str, str],
    landing: str,
):  # fmt: skip
    application_id = _accept(engine, client, BOARD)
    redirects[GO], pages[landing] = landing, "<html></html>"

    assert _paste(client, application_id, GO).status_code == 200

    assert _form_url(engine, application_id) == (landing, None)


def test_a_pasted_url_landing_on_another_site_s_form_from_welcome_to_the_jungle_keeps_it(
    engine: Engine, client: TestClient, pages: dict[str, str], redirects: dict[str, str]
):
    application_id = _accept(engine, client, BOARD)
    redirects[GO], pages[BRIGHTLAKE] = BRIGHTLAKE, "<html></html>"
    pages[WTTJ_JOB] = f'<a href="{BRIGHTLAKE}">Postuler</a>'

    assert _paste(client, application_id, GO).status_code == 200

    assert _form_url(engine, application_id) == (BRIGHTLAKE, None)


def test_a_jobteaser_apply_link_that_redirects_is_stored_as_the_final_url(
    engine: Engine, client: TestClient, tmp_path: Path, pages: dict[str, str],
    redirects: dict[str, str],
):  # fmt: skip
    application_id = _jobteaser(engine, client, tmp_path)
    redirects[GO], pages[GREENHOUSE] = GREENHOUSE, "<html></html>"

    assert _post(client, application_id, _offer_page(f'<a href="{GO}">Postuler</a>')) == 204

    assert _form_url(engine, application_id) == (GREENHOUSE, None)


def test_a_url_already_on_an_ats_is_stored_as_given_without_a_request(
    engine: Engine, client: TestClient, asked: list[str]
):
    application_id = _accept(engine, client, BOARD)
    asked.clear()

    assert _paste(client, application_id, WORKDAY_JOB).status_code == 200

    assert (_form_url(engine, application_id), asked) == ((WORKDAY_JOB, None), [])


def test_a_pasted_url_httpx_refuses_is_stored_as_pasted(engine: Engine, client: TestClient):
    application_id = _accept(engine, client, BOARD)
    bad = "https://exa\x00mple.org/form"  # passes the form's check, httpx refuses it

    assert _paste(client, application_id, bad).status_code == 200
    assert _form_url(engine, application_id) == (bad, None)


NORTHFIELD = "https://jobs.northfield.example/offer/7"
BRIGHTLAKE = "https://careers.brightlake.example/jobs/42"
RECRUITEE = "https://brightlake.recruitee.com/o/data-engineer"


def _data(url: str, key: str = "applyUrl") -> str:
    return f'<script>window.__DATA__ = {{"{key}":"{url}"}}</script>'


def _board_form(
    engine: Engine, client: TestClient, pages: dict[str, str], html: str
) -> tuple[str | None, str | None]:
    pages[NORTHFIELD] = html
    return _form_url(engine, _accept(engine, client, NORTHFIELD))


def test_a_board_page_with_no_apply_link_takes_the_url_of_its_apply_data_key(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    form = _board_form(engine, client, pages, "<main>Data engineer</main>" + _data(BRIGHTLAKE))

    assert form == (BRIGHTLAKE, None)


@pytest.mark.parametrize("key", ["applyUrl", "APPLY_URL", "externUrl", "applyLink"])
def test_a_data_key_starting_with_apply_or_extern_in_any_case_gives_its_url(
    engine: Engine, client: TestClient, pages: dict[str, str], key: str
):
    assert _board_form(engine, client, pages, _data(BRIGHTLAKE, key)) == (BRIGHTLAKE, None)


def test_a_data_key_in_an_escaped_json_string_is_decoded(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    escaped = r"\"applyUrl\":\"https://careers.brightlake.example/jobs/42?a=1&b=2\""
    page = '<script>self.__next_f.push([1,"{' + escaped + '}"])</script>'

    assert _board_form(engine, client, pages, page) == (BRIGHTLAKE + "?a=1&b=2", None)


def test_the_first_usable_data_value_wins_over_null_and_text_values(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    page = (
        f'<script>{{"applyUrl":null,"applyLabel":"Postuler","applyUrl2":"{BRIGHTLAKE}"}}</script>'
    )

    assert _board_form(engine, client, pages, page) == (BRIGHTLAKE, None)


def test_a_postuler_link_wrapping_a_url_that_leaves_the_site_gives_the_wrapped_url(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    out = "https://jobs.northfield.example/out?to=" + quote(BRIGHTLAKE, safe="")

    assert _board_form(engine, client, pages, _link(out)) == (BRIGHTLAKE, None)


def test_a_wrapped_url_goes_through_the_workday_rule(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    out = "/out?to=" + quote(WORKDAY_JOB + "/apply", safe="")

    form = _board_form(engine, client, pages, f'<a href="{out}">Apply</a>')

    assert form == (f"{WORKDAY_JOB}/apply/applyManually", None)


def test_a_known_ats_url_in_the_page_source_is_the_form(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    page = f'<script>var jobs = ["https://www.lever.co/", "{RECRUITEE}"];</script>'

    assert _board_form(engine, client, pages, page) == (RECRUITEE, None)


def test_a_data_url_that_redirects_is_stored_as_the_final_url(
    engine: Engine, client: TestClient, pages: dict[str, str], redirects: dict[str, str]
):
    redirects[BRIGHTLAKE], pages[GREENHOUSE] = GREENHOUSE, "<html></html>"

    assert _board_form(engine, client, pages, _data(BRIGHTLAKE)) == (GREENHOUSE, None)


def _link(href: str, label: str = "Postuler") -> str:
    return f'<a href="{href}">{label}</a>'


@pytest.mark.parametrize(
    "page",
    [
        _data("https://jobs.northfield.example/apply/7"),  # its own site
        _data("https://www.northfield.example/apply/7"),
        _data("mailto:jobs@example.org"),
        _data("javascript:void(0)"),
        _data("ftp://careers.brightlake.example/jobs/42"),
        _data(""),
        f'<script>{{"applyUrl":null,"url":"{BRIGHTLAKE}"}}</script>',
        _data(BRIGHTLAKE, "other"),  # not an apply or extern key
        f'<p>"applyUrl":"{BRIGHTLAKE}"</p>',  # not in a script
        '<script>var u = "https://brightlake.recruitee.com/";</script>',  # no path
        '<script>var u = "ftp://brightlake.recruitee.com/o/data-engineer";</script>',
        '<script>var u = "https://jobs.lever.co.northfield.example/x";</script>',
    ],
)
def test_a_page_without_a_usable_data_url_records_an_error_and_pasting_works(
    engine: Engine, client: TestClient, pages: dict[str, str], page: str
):
    pages[NORTHFIELD] = page
    application_id = _accept(engine, client, NORTHFIELD)

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "page_no_form")
    assert application.state == "created"


LESJEUDIS_ID = "0a1b2c3d-0000-4000-8000-000000000001"
LESJEUDIS = f"https://lesjeudis.com/offers/{LESJEUDIS_ID}"
LESJEUDIS_API = f"https://api.lesjeudis.com/api/v1/offers/{LESJEUDIS_ID}"
SMARTRECRUITERS = "https://jobs.smartrecruiters.com/Brightlake/123"


def _lesjeudis(**fields: object) -> str:
    return json.dumps({"status": "active", "apply_kind": "external_redirect", **fields})


def test_a_lesjeudis_offer_s_form_is_the_external_apply_url_of_its_api_not_its_page(
    engine: Engine, client: TestClient, pages: dict[str, str], asked: list[str]
):
    pages[LESJEUDIS_API] = _lesjeudis(external_apply_url=SMARTRECRUITERS)
    pages[LESJEUDIS] = '<a href="/apply">Postuler</a>'  # LesJeudis's page is not asked

    application = _application(engine, _accept(engine, client, LESJEUDIS))

    assert (application.form_url, application.form_url_error) == (SMARTRECRUITERS, None)
    assert application.state == "created"
    assert asked == [LESJEUDIS_API]
    assert _row(client)["form_url"] == SMARTRECRUITERS  # the form is asked for


@pytest.mark.parametrize("apply_url", [None, "", "javascript:alert(1)", "ftp://example.org/job"])
def test_a_lesjeudis_offer_without_an_http_apply_url_has_no_form_and_the_url_can_be_pasted(
    engine: Engine, client: TestClient, pages: dict[str, str], apply_url: str | None
):
    pages[LESJEUDIS_API] = _lesjeudis(external_apply_url=apply_url)
    application_id = _accept(engine, client, LESJEUDIS)

    application = _application(engine, application_id)
    assert (application.form_url, application.form_url_error) == (None, "page_no_form")

    assert _paste(client, application_id, LEVER).status_code == 200
    assert _form_url(engine, application_id) == (LEVER, None)


@pytest.mark.parametrize(
    "href",
    [
        "/out?to=mailto%3Ajobs%40example.org",
        "/out?to=https%3A%2F%2Fwww.northfield.example%2Fx",
        "/out",
    ],
)
def test_a_postuler_link_wrapping_no_url_that_leaves_the_site_is_the_form_itself(
    engine: Engine, client: TestClient, pages: dict[str, str], href: str
):
    form = _board_form(engine, client, pages, _link(href) + _data(BRIGHTLAKE))

    assert form == ("https://jobs.northfield.example" + href, None)


def test_a_page_s_apply_link_wins_over_its_data(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    page = _link("/apply/7") + _data(BRIGHTLAKE) + f"<p>{RECRUITEE}</p>"

    assert _board_form(engine, client, pages, page) == (f"{NORTHFIELD[:-8]}/apply/7", None)


def test_a_page_linking_to_an_ats_wins_over_its_data(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    page = _data(BRIGHTLAKE) + _link(LEVER, "ici")

    assert _board_form(engine, client, pages, page) == (LEVER, None)


def test_a_linkedin_page_with_no_safety_link_takes_the_url_of_its_apply_data_key(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _linkedin(engine, client, tmp_path)

    assert _post(client, application_id, "<main>Data engineer</main>" + _data(BRIGHTLAKE)) == 204

    assert _form_url(engine, application_id) == (BRIGHTLAKE, None)
    assert _application(engine, application_id).state == "created"
    assert _listed(client) == []


def test_a_linkedin_safety_link_wins_over_the_page_s_data(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _linkedin(engine, client, tmp_path)

    assert _post(client, application_id, _apply(ASHBY) + _data(BRIGHTLAKE)) == 204

    assert _form_url(engine, application_id) == (ASHBY, None)


@pytest.mark.parametrize(
    "page",
    [
        "<main>Data engineer</main>",
        _data("https://www.linkedin.com/jobs/view/4100000001"),  # LinkedIn's own site
        _data("mailto:jobs@example.org"),
        _link("https://www.linkedin.com/jobs/view/1?to=mailto%3Ajobs%40example.org"),
        _link("https://www.linkedin.com/jobs/view/1?to=https%3A%2F%2Fwww.linkedin.com%2Fx"),
        _link("https://www.linkedin.com/jobs/view/1?to=" + quote(BRIGHTLAKE, safe=""), "Save"),
    ],
)
def test_a_linkedin_page_with_no_usable_url_keeps_its_error_and_is_not_fetched_again(
    engine: Engine, client: TestClient, tmp_path: Path, page: str
):
    application_id = _linkedin(engine, client, tmp_path)

    assert _post(client, application_id, page) == 204

    assert _form_url(engine, application_id) == (None, "linkedin_no_link")
    assert _listed(client) == []
    assert _post(client, application_id, _data(BRIGHTLAKE)) == 409
    assert _paste(client, application_id, LEVER).status_code == 200


def test_a_jobteaser_postuler_link_wrapping_a_url_gives_the_wrapped_url(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)
    wrapper = "https://www.jobteaser.com/out?to=" + quote(BRIGHTLAKE, safe="")

    assert _post(client, application_id, _offer_page(_link(wrapper))) == 204

    assert _form_url(engine, application_id) == (BRIGHTLAKE, None)


def test_a_jobteaser_page_with_no_link_takes_an_apply_data_key_in_any_script(
    engine: Engine, client: TestClient, tmp_path: Path
):
    application_id = _jobteaser(engine, client, tmp_path)

    assert _post(client, application_id, _offer_page(BUTTON) + _data(BRIGHTLAKE)) == 204

    assert _form_url(engine, application_id) == (BRIGHTLAKE, None)


def test_a_lesjeudis_workday_apply_url_goes_through_the_workday_rule(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    pages[LESJEUDIS_API] = _lesjeudis(external_apply_url=f"{WORKDAY_JOB}/apply")

    application = _application(engine, _accept(engine, client, LESJEUDIS))

    assert application.form_url == f"{WORKDAY_JOB}/apply/applyManually"


def test_a_lesjeudis_api_that_fails_leaves_the_failure_and_the_paste_hint(
    engine: Engine, client: TestClient, pages: dict[str, str], timeouts: set[str]
):
    gone = _application(engine, _accept(engine, client, LESJEUDIS))  # the API answers 404
    pages[LESJEUDIS_API + "-b"] = "not json"
    timeouts.add(LESJEUDIS_API + "-c")
    garbled = _application(engine, _accept(engine, client, LESJEUDIS + "-b"))
    silent = _application(engine, _accept(engine, client, LESJEUDIS + "-c"))

    assert (gone.form_url, gone.form_url_error) == (None, "page_http:404")
    assert (garbled.form_url, garbled.form_url_error) == (None, "page_not_read:PageError")
    assert (silent.form_url, silent.form_url_error) == (None, "page_not_read:ReadTimeout")


def test_a_postuler_link_to_the_page_itself_is_no_form(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    form = _board_form(engine, client, pages, _link("#postuler", "Postuler sur le site"))

    assert form == (None, "page_no_form")  # the form_reader clicks it (ADR 0013)


HELLOWORK = "https://www.hellowork.com/fr-fr/emplois/4242.html"
HELLOWORK_FORM = "https://www.hellowork.com/fr-fr/candidature/4242"  # its form as before
GOOGLE_JOBS = "https://www.google.fr/search?q=Data+Engineer+Brightlake&ibp=htl;jobs"
BRIGHTLAKE_LEVER = "https://jobs.lever.co/brightlake/42"
BRIGHTLAKE_WORKDAY = "https://brightlake.wd3.myworkdayjobs.com/fr-FR/careers/job/Lyon/Data_R-0042"
INDEED = "https://fr.indeed.com/viewjob?jk=4242"


def _hellowork(engine: Engine, client: TestClient, pages: dict[str, str]) -> int:
    """An accepted fictional HelloWork offer « Data Engineer » at Brightlake, before its search."""
    pages[HELLOWORK] = '<main>Data Engineer</main><a href="/fr-fr/candidature/4242">Postuler</a>'
    return _accept(engine, client, HELLOWORK, "alert_hellowork", title="Data Engineer",
                   company="Brightlake", search=True)  # fmt: skip


def _google(company: str, links: list[tuple[str, str]]) -> str:
    """A fictional Google Jobs page: another offer's card, then a « Data Engineer » at company."""
    apply = "".join(f'<a href="{url}">Postuler sur {site}</a>' for site, url in links)
    return (
        "<ul><li><h2>Chef de projet</h2><div>Saule</div>"
        '<a href="https://jobs.ashbyhq.com/saule/1">Postuler sur Ashby</a></li>'
        f"<li><h2>Data Engineer</h2><div>{company}</div><div>Lyon</div><div>CDI</div>{apply}"
        "</li></ul>"
    )


def test_a_board_offer_waits_for_its_google_jobs_search_which_the_extension_is_given(
    engine: Engine, client: TestClient, pages: dict[str, str], asked: list[str]
):
    application_id = _hellowork(engine, client, pages)

    assert _form_url(engine, application_id) == (None, "google_waiting")
    assert _listed(client) == [{"application_id": application_id, "url": GOOGLE_JOBS}]
    assert asked == []  # the board's page is read only when Google gives no direct form


def test_the_employer_s_link_on_the_offer_s_google_card_is_its_form_after_redirects(
    engine: Engine, client: TestClient, pages: dict[str, str], redirects: dict[str, str]
):
    application_id = _hellowork(engine, client, pages)
    redirects[BRIGHTLAKE], pages[f"{BRIGHTLAKE}/apply"] = f"{BRIGHTLAKE}/apply", "<html></html>"
    page = _google("Brightlake", [("HelloWork", HELLOWORK), ("Brightlake", BRIGHTLAKE)])

    assert _post(client, application_id, page) == 204

    assert _form_url(engine, application_id) == (f"{BRIGHTLAKE}/apply", None)
    assert _application(engine, application_id).state == "created"
    assert _listed(client) == []
    assert _post(client, application_id, page) == 409  # searched once


@pytest.mark.parametrize(
    ("link", "form"),
    [
        (BRIGHTLAKE_LEVER, BRIGHTLAKE_LEVER),
        (f"{BRIGHTLAKE_WORKDAY}/apply", f"{BRIGHTLAKE_WORKDAY}/apply/applyManually"),  # Workday
    ],
)
def test_an_ats_link_on_the_offer_s_google_card_is_its_form(
    engine: Engine, client: TestClient, pages: dict[str, str], asked: list[str], link: str,
    form: str,
):  # fmt: skip
    application_id = _hellowork(engine, client, pages)
    page = _google("Brightlake", [("HelloWork", HELLOWORK), ("ATS", link)])

    assert _post(client, application_id, page) == 204

    assert _form_url(engine, application_id) == (form, None)
    assert asked == []


NORTHWIND_WORKDAY = "https://northwind.wd3.myworkdayjobs.com/fr-FR/careers/job/Lyon/Data_R-0042"
ORION_TEAMTAILOR = "https://groupeorion-1700000000.teamtailor.com/jobs/5550001-data-engineer"


def test_another_company_s_ats_link_on_the_card_is_skipped_for_the_offer_s_own(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    pages[HELLOWORK] = '<main>Data Engineer</main><a href="/fr-fr/candidature/4242">Postuler</a>'
    application_id = _accept(engine, client, HELLOWORK, "alert_hellowork", title="Data Engineer",
                             company="Northwind Audit", search=True)  # fmt: skip
    page = _google("Northwind Audit", [("Teamtailor", ORION_TEAMTAILOR),
                                       ("Workday", f"{NORTHWIND_WORKDAY}/apply")])  # fmt: skip

    assert _post(client, application_id, page) == 204

    taken = direct_form(page, "Data Engineer", "Northwind Audit", None)
    assert taken == f"{NORTHWIND_WORKDAY}/apply"
    assert _form_url(engine, application_id) == (f"{NORTHWIND_WORKDAY}/apply/applyManually", None)


def test_with_only_another_company_s_ats_link_the_form_is_found_as_without_the_search(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    pages[HELLOWORK] = '<main>Data Engineer</main><a href="/fr-fr/candidature/4242">Postuler</a>'
    application_id = _accept(engine, client, HELLOWORK, "alert_hellowork", title="Data Engineer",
                             company="Northwind Audit", search=True)  # fmt: skip
    page = _google("Northwind Audit", [("Teamtailor", ORION_TEAMTAILOR)])

    assert direct_form(page, "Data Engineer", "Northwind Audit", None) is None
    assert _post(client, application_id, page) == 204

    assert _form_url(engine, application_id) == (HELLOWORK_FORM, None)
    assert _application(engine, application_id).state == "created"
    assert _post(client, application_id, page) == 409  # searched once


@pytest.mark.parametrize(
    ("company", "link"),
    [
        ("Northwind Audit France", "https://northwind.teamtailor.com/jobs/5550001-data"),
        ("Northwind Audit France", "https://northwind-audit.teamtailor.com/jobs/5550001-data"),
        ("Northwind Audit", "https://northwindaudit2.teamtailor.com/jobs/5550001-data"),
        ("Northwind Audit", "https://apply.workable.com/northwind-audit/j/AB12CD34EF"),
        ("Northwind Audit", "https://careers.northwindaudit.example/jobs/42"),  # the employer's own
        ("Northwind Audit", "https://jobs.taleez.com/apply/data-engineer-5550001"),  # no slug
    ],
)
def test_an_ats_link_whose_slug_names_the_company_or_has_none_is_kept(company: str, link: str):
    page = _google(company, [("ATS", link)])

    assert direct_form(page, "Data Engineer", company, None) == link


@pytest.mark.parametrize(
    "page",
    [
        "<main>Aucune offre ne correspond à votre recherche.</main>",  # no card
        _google("Brightlake", [("HelloWork", HELLOWORK), ("Indeed", INDEED)]),  # boards only
        "",
        None,  # the extension could not read Google's page
    ],
)
def test_a_google_page_with_no_direct_form_or_a_failed_read_finds_the_form_as_before(
    engine: Engine, client: TestClient, pages: dict[str, str], page: str | None
):
    application_id = _hellowork(engine, client, pages)

    sent = (
        _post(client, application_id, page)
        if page is not None
        else _fail(client, application_id, {})
    )

    assert sent == 204
    assert _form_url(engine, application_id) == (HELLOWORK_FORM, None)
    assert _application(engine, application_id).state == "created"
    assert _listed(client) == []
    assert _fail(client, application_id, {}) == 409  # searched once


def test_a_board_page_that_fails_after_the_search_records_its_error_once(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    application_id = _hellowork(engine, client, pages)
    del pages[HELLOWORK]  # the board answers 404

    assert _post(client, application_id, _google("Brightlake", [("Indeed", INDEED)])) == 204

    assert _form_url(engine, application_id) == (None, "page_http:404")
    assert _application(engine, application_id).state == "created"
    assert _listed(client) == []
    assert _post(client, application_id, _google("Brightlake", [("Lever", LEVER)])) == 409
    assert _paste(client, application_id, LEVER).status_code == 200


def test_a_card_of_another_company_with_the_same_title_is_never_taken(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    application_id = _hellowork(engine, client, pages)
    northfield = [("Northfield", "https://careers.northfield.example/jobs/42"),
                  ("Lever", "https://jobs.lever.co/northfield/42")]  # fmt: skip

    assert _post(client, application_id, _google("Northfield", northfield)) == 204

    assert _form_url(engine, application_id) == (HELLOWORK_FORM, None)


@pytest.mark.parametrize(
    ("url", "source", "form"),
    [
        (LEVER, None, (LEVER, None)),
        (BRIGHTLAKE, None, (f"{BRIGHTLAKE}/apply", None)),  # the employer's own site
        (LINKEDIN, "alert_linkedin", (None, "linkedin_waiting")),
        ("https://www.google.com/search?q=data+engineer", "alert_google", (None, "page_not_ours")),
    ],
)
def test_an_offer_on_an_ats_or_its_employer_s_site_linkedin_s_or_from_google_is_not_searched(
    engine: Engine, client: TestClient, pages: dict[str, str], url: str, source: str | None,
    form: tuple[str | None, str | None],
):  # fmt: skip
    pages[BRIGHTLAKE] = '<a href="/jobs/42/apply">Postuler</a>'

    application_id = _accept(engine, client, url, source, title="Data Engineer",
                             company="Brightlake", search=True)  # fmt: skip

    assert _form_url(engine, application_id) == form
    assert GOOGLE_JOBS not in [page["url"] for page in _listed(client)]


def test_a_url_pasted_while_google_was_read_is_kept(
    engine: Engine, client: TestClient, pages: dict[str, str]
):
    application_id = _hellowork(engine, client, pages)
    assert _paste(client, application_id, LEVER).status_code == 200
    assert _listed(client) == []

    google = _google("Brightlake", [("Lever", BRIGHTLAKE_LEVER)])
    assert _post(client, application_id, google) == 409
    assert _fail(client, application_id, {}) == 409

    assert _form_url(engine, application_id) == (LEVER, None)


def test_a_url_pasted_while_the_board_page_was_read_after_the_search_is_kept(
    engine: Engine, client: TestClient, pages: dict[str, str],
    meanwhile: dict[str, Callable[[], object]],
):  # fmt: skip
    application_id = _hellowork(engine, client, pages)
    meanwhile[HELLOWORK] = lambda: _paste(client, application_id, LEVER)

    assert _fail(client, application_id, {}) == 409

    assert _form_url(engine, application_id) == (LEVER, None)
    assert _listed(client) == []
