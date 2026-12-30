"""Copilot says when a person of the company is already in touch with the candidate (#1551): the
real app, SQLite and migrations, against a fake Graph and model.

Paths of the values a check sets or clears: the click, the tab applAI asked for and Take over; a
start while a check runs and after it; a check that fails after one that found nothing, and after
one that found a contact; applAI started again during a check; a send and a drop meanwhile; Take
over during a check. The supervisor, the retries of a stage and by hand start no check."""

import json
import logging
import threading
import time
from collections.abc import Callable, Generator, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import httpx2
import pytest
from copilot_pages import copilot as click
from copilot_sending import copilot_post, sending_app
from fake_microsoft import CLIENT_ID, NOW, FakeMicrosoft, Mail, alert_mail, signed_in_mailbox
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from helpers import EXTENSION_ID
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind, Usage
from applai.app import create_app
from applai.apply import copilot_take_over
from applai.models import AgentRun, Application, Offer
from applai.offers.company_contact import SYSTEM_PROMPT
from applai.watch.mail import Mailbox
from applai.watch.scan import Watch

EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
TAB = 812
QUOTE = "Seriez-vous disponible jeudi pour un appel ?"
DAY = NOW - timedelta(days=8)
CALL = Mail(
    "call",
    "camille@brightlake.example",
    DAY,
    f"Bonjour, {QUOTE} Camille, Brightlake",
    "Votre profil",
    "Camille Martin",
)


def _mail(
    text: str,
    sender: str = "camille@example.org",
    subject: str = "",
    days: int = 8,
    name: str = "Camille Martin",
) -> Mail:
    return Mail(f"mail-{days}", sender, NOW - timedelta(days=days), text, subject, name)


def _says(contact: bool = True, sure: bool = True, mail: int | None = 1, quote: str = QUOTE):
    said = {"contact": contact, "sure": sure, "mail": mail, "person": "Camille Martin"}
    return AgentResult(output=said | {"quote": quote}, usage=Usage(model="claude-haiku-5-5"))


NOBODY = _says(contact=False, sure=True, mail=None, quote="")
FOUND = {"sure": True, "person": "Camille Martin", "on": f"{DAY:%Y-%m-%d}", "quote": QUOTE}


class Model:
    """The company_contact agent: answers says what it answers; held, a run goes on until it is let
    go, or told to end."""

    def __init__(self, *answers: AgentResult | Exception) -> None:
        self.answers, self.specs = list(answers), list[AgentSpec]()
        self.go, self.at_work = threading.Event(), threading.Semaphore(0)
        self.go.set()

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        self.at_work.release()
        assert self.go.wait(20)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def stop(self, spec: AgentSpec) -> None:
        self.go.set()

    @contextmanager
    def held(self) -> Generator[None]:
        self.go.clear()
        try:
            yield
        finally:
            self.go.set()

    def given(self, run: int = -1) -> list[str]:
        """The texts of the mails a run was given, in order."""
        return [mail["text"] for mail in json.loads(self.specs[run].input)["mails"]]


@pytest.fixture
def model() -> Model:
    return Model()


type Open = Callable[..., TestClient]


@pytest.fixture
def opened(candidate_dir: Path, microsoft: FakeMicrosoft, model: Model) -> Iterator[Open]:
    """Starts applAI, signed in to the mailbox unless client_id is none."""
    signed_in_mailbox(candidate_dir, microsoft)
    clients: list[TestClient] = []

    def start(client_id: str | None = CLIENT_ID) -> TestClient:
        watch = Watch(http=microsoft.client, runner=AgentRunner(model), ms_client_id=client_id)
        app = create_app(candidate_dir, candidate_dir / "none", watch, clock=lambda: NOW)
        client = TestClient(app, base_url="http://127.0.0.1", headers=EXTENSION)
        clients.append(client.__enter__())
        return client

    yield start
    model.go.set()
    for client in clients:
        client.__exit__(None, None, None)


def _page(company: str, title: str = "Data engineer") -> str:
    posting = {
        "@type": "JobPosting",
        "title": title,
        "description": "<p>Des données.</p>",
        "hiringOrganization": {"@type": "Organization", "name": company},
    }
    script = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    return f"<html><head>{script}</head><body><main><p>Des données.</p></main></body></html>"


def _url(offer: str) -> str:
    return f"https://jobs.example.org/{offer}"


def _start(client: TestClient, company: str = "Brightlake", offer: str = "data") -> int:
    started = click(client, _url(offer), _page(company, f"Poste {offer}"), code_fill=True)
    assert started.status_code == 202, started.text
    return started.json()["application_id"]


def _shown(client: TestClient, url: str = _url("data")) -> dict[str, Any] | None:
    answer = client.get("/api/browser/copilot", params={"url": url})
    assert answer.status_code == 200, answer.text
    return answer.json()["contact"]


def _ended(client: TestClient, url: str = _url("data")) -> tuple[str, dict[str, Any] | None]:
    """The state and the contact shown once no check runs."""
    for _ in range(400):
        shown = _shown(client, url)
        assert shown is not None
        if not shown["checking"]:
            return shown["state"], shown["contact"]
        time.sleep(0.02)
    raise AssertionError("the check never ended")


def _row(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


INVITE = f"Entretien Data engineer, Brightlake. Réunion Teams. {QUOTE}"


@pytest.mark.parametrize(
    "mail",
    [
        CALL,
        _mail(INVITE, "camille@brightlake.example", "Invitation : entretien"),
        _mail(INVITE, "no-reply@hiring.example", name="Brightlake Recrutement"),
        _mail(f"Mon client Brightlake cherche un data engineer. {QUOTE}", "lea@cabinet.example"),
    ],
    ids=["call", "calendar", "no-reply", "recruiter"],
)
def test_a_person_in_touch_is_found_and_said_with_the_day_and_the_sentence(
    opened: Open, microsoft: FakeMicrosoft, model: Model, engine: Engine, mail: Mail
):
    microsoft.mails.append(mail)
    model.answers.append(_says())
    client = opened()
    application_id = _start(client)

    assert _ended(client) == ("found", FOUND)
    since = NOW - timedelta(days=30)
    assert microsoft.searches == [rf'"\"Brightlake\" AND received>={since:%Y-%m-%d}"']
    [spec] = model.specs
    assert (spec.name, spec.model, spec.effort) == ("company_contact", "claude-haiku-5-5", "low")
    with Session(engine) as session:
        assert session.scalars(select(AgentRun.application_id)).all() == [application_id]


@pytest.mark.parametrize(
    ("company", "answer", "quote"),
    [
        ("Brightlake", _says(sure=False), QUOTE),
        ("Brightlake Cloud Services", _says(), QUOTE),
        ("Brightlake", _says(quote="Nous vous proposons le poste."), ""),
    ],
    ids=["not sure", "first word alone", "a sentence the mail does not hold"],
)
def test_a_doubtful_one_is_a_possible_contact(
    opened: Open, microsoft: FakeMicrosoft, model: Model, company: str, answer: Any, quote: str
):
    microsoft.mails.append(CALL)
    model.answers.append(answer)
    client = opened()
    _start(client, company)
    assert _ended(client) == ("possible", FOUND | {"sure": False, "quote": quote})


def test_a_refusal_closes_what_came_before_it_and_a_person_who_writes_after_it_is_a_contact(
    opened: Open, microsoft: FakeMicrosoft, model: Model
):
    refusal = "Brightlake ne donnera pas suite à votre candidature."
    microsoft.mails += [CALL, _mail(refusal, days=4)]
    model.answers += [NOBODY, _says()]
    client = opened()
    _start(client)
    assert _ended(client) == ("none", None)
    assert model.given() == [refusal, CALL.html]  # newest first
    assert "A refusal closes what came before it" in SYSTEM_PROMPT

    microsoft.mails.append(_mail(f"Un autre poste chez Brightlake ? {QUOTE}", days=1))
    _start(client)
    assert _ended(client) == ("found", FOUND | {"on": f"{NOW - timedelta(days=1):%Y-%m-%d}"})


@pytest.mark.parametrize(
    ("company", "text", "named"),
    [
        ("Brightlake", "Brightlake a bien reçu votre candidature.", "acknowledgment of receipt"),
        ("Brightlake", "Les offres du jour : Brightlake", "a job alert"),
        ("Brightlake", "La lettre de Brightlake, numéro 12", "a newsletter"),
        ("Brightlake", "Votre facture Brightlake", "an invoice"),
        ("Brightlake", "Webinaire de Brightlake, sur Zoom", "a webinar, a job fair"),
        ("Brightlake", "Je suis disponible, Brightlake. Jeanne", "a mail the candidate wrote"),
        ("Brightlake", "Un poste chez Héron, ex Brightlake", "a job at another company"),
        ("Pivoine", "Votre bouquet : une pivoine rose", "the flower"),
    ],
)
def test_near_misses_named_by_the_prompt_are_no_contact(
    opened: Open, microsoft: FakeMicrosoft, model: Model, company: str, text: str, named: str
):
    microsoft.mails.append(_mail(text))
    model.answers.append(NOBODY)
    client = opened()
    _start(client, company)
    assert _ended(client) == ("none", None)
    assert model.given() == [text]
    assert named in SYSTEM_PROMPT


def test_code_leaves_out_alerts_github_the_candidates_own_mails_and_a_longer_word(
    opened: Open, microsoft: FakeMicrosoft, model: Model
):
    alert = alert_mail("linkedin").sender
    own = "Jeanne.Dupont@example.org"
    microsoft.mails += [_mail("Pivoine", sender) for sender in (alert, "notifications@github.com")]
    microsoft.mails += [_mail("Pivoine", own), _mail("Des pivoines", "a@pivoines.example")]
    microsoft.mails.append(_mail("Pivoine", days=31))
    client = opened()
    _start(client, "Pivoine")
    assert _ended(client) == ("none", None)
    assert (len(microsoft.searches), model.specs) == (2, [])


@pytest.mark.parametrize(
    ("company", "text"),
    [
        ("L'Atelier", "Chez L\N{RIGHT SINGLE QUOTATION MARK}Atelier"),
        ("L\N{RIGHT SINGLE QUOTATION MARK}Atelier SAS", "Chez L'ATELIER"),
        ("Énergie\N{NO-BREAK SPACE}Brume (France)", "Chez energie\nbrume"),
        ("Réply", "Chez Reply"),
    ],
)
def test_a_name_is_found_however_the_mail_writes_it(
    opened: Open, microsoft: FakeMicrosoft, model: Model, company: str, text: str
):
    microsoft.mails.append(_mail(f"{text} : {QUOTE}"))
    model.answers.append(_says())
    client = opened()
    _start(client, company)
    assert _ended(client)[0] == "found"


FAILURES: dict[str, tuple[Any, str]] = {
    "not set up": (None, "Outlook is not set up"),
    "expired": ("revoked", "run applai mail login"),
    "graph": (500, "HTTP 500"),
    "network": (httpx2.ConnectError("https://graph?secret"), "ConnectError"),
    "agent": (AgentError("company_contact", FailureKind.TIMEOUT), "timeout"),
    "no mail": (_says(mail=None), "a contact in no mail given"),
    "unknown mail": (_says(mail=2), "schema_mismatch"),
}


@pytest.mark.parametrize("before", ["nothing", "none", "found"])
@pytest.mark.parametrize("failure", FAILURES)
def test_a_check_that_fails_never_reads_as_nothing_found_and_keeps_a_contact_found_before(
    opened: Open,
    microsoft: FakeMicrosoft,
    model: Model,
    engine: Engine,
    caplog: pytest.LogCaptureFixture,
    before: str,
    failure: str,
):
    microsoft.mails.append(CALL)
    if before != "nothing":
        model.answers.append(_says() if before == "found" else NOBODY)
        first = opened()
        _start(first)
        assert _ended(first)[0] == before
    what, cause = FAILURES[failure]
    microsoft.revoked = what == "revoked"
    if failure in ("graph", "network"):
        microsoft.search_failures.append(what)
    elif not isinstance(what, str | None):
        model.answers.append(what)
    client = opened(None if what is None else CLIENT_ID)

    with caplog.at_level(logging.WARNING, "applai.offers.company_contact"):
        application_id = _start(client)
        kept = ("found", FOUND) if before == "found" else ("not_checked", None)
        assert _ended(client) == kept

    assert cause in caplog.text
    assert not any(word in caplog.text for word in (QUOTE, "Camille", "secret"))
    assert _row(engine, application_id).state == "created"  # started all the same


def test_more_mails_than_the_agent_reads_and_no_contact_in_those_is_not_checked(
    opened: Open, microsoft: FakeMicrosoft, model: Model
):
    microsoft.mails += [_mail(f"Brightlake {n} " + "x" * 3000, days=n) for n in range(1, 22)]
    model.answers += [NOBODY, NOBODY]
    client = opened()
    _start(client)
    assert _ended(client) == ("not_checked", None)
    assert [text[:13].strip() for text in model.given()] == [
        f"Brightlake {n}" for n in range(1, 21)
    ]
    assert {len(text) for text in model.given()} == {2000}

    microsoft.mails.pop()
    _start(client)
    assert _ended(client) == ("none", None)


def test_an_offer_with_no_company_and_one_taken_before_this_check_are_not_checked(
    opened: Open, engine: Engine, model: Model
):
    client = opened()
    _, before = sending_app(engine)
    assert _ended(client, before) == ("not_checked", None)
    _start(client)
    assert _ended(client) == ("none", None)
    with Session(engine) as session, session.begin():
        session.scalars(select(Offer).where(Offer.url == _url("data"))).one().company = ""
    _start(client)
    assert (_ended(client), model.specs) == (("not_checked", None), [])


def _by_click(client: TestClient, engine: Engine) -> tuple[int, str]:
    return _start(client), _url("data")


def _by_tab(client: TestClient, engine: Engine) -> tuple[int, str]:
    at = NOW.replace(tzinfo=None)
    aid, url = sending_app(engine, "created", copilot=False, tab_asked_at=at, lock_tab=None)
    assert client.post(f"/api/browser/code-fills/{aid}/tab", json={"tab_id": TAB}).is_success
    return aid, url


def _by_take_over(client: TestClient, engine: Engine) -> tuple[int, str]:
    aid, url = sending_app(engine, "reviewed", copilot=False, fill_count=1, review_problems=[])
    assert _shown(client, url) is None  # not copilot's yet
    assert copilot_post(client, aid, "take-over", {"tab_id": TAB}) == 204
    return aid, url


@pytest.mark.parametrize("start", [_by_click, _by_tab, _by_take_over])
def test_each_start_checks_once_and_no_state_of_the_check_holds_the_candidates_send(
    opened: Open, microsoft: FakeMicrosoft, model: Model, engine: Engine, start: Any
):
    microsoft.mails.append(CALL)
    model.answers += [_says()]
    client = opened()
    runner = cast(Any, client.app).state.watch.runner

    with model.held():
        aid, url = start(client, engine)
        assert model.at_work.acquire(timeout=20)
        shown = _shown(client, url)
        assert shown is not None and (shown["state"], shown["checking"]) == ("checking", True)
        assert runner.running() == {}  # no stage takes it for its own agent
        before = client.get("/api/browser/locks").json()
        assert not any(lock.get("working") for lock in before)
        updated = _row(engine, aid).updated_at

    assert _ended(client, url) == ("found", FOUND)
    assert (len(model.specs), client.get("/api/browser/locks").json()) == (1, before)
    assert _row(engine, aid).updated_at == updated  # the supervisor counts from it


def test_a_start_during_a_check_starts_none_and_one_after_it_checks_again(
    opened: Open, microsoft: FakeMicrosoft, model: Model
):
    microsoft.mails.append(CALL)
    model.answers += [_says(), NOBODY]
    client = opened()
    with model.held():
        _start(client)
        assert model.at_work.acquire(timeout=20)
        _start(client)
        assert len(model.specs) == 1
    assert _ended(client) == ("found", FOUND)

    with model.held():
        _start(client)
        assert model.at_work.acquire(timeout=20)
        shown = _shown(client)  # the contact stays in sight meanwhile
        assert shown is not None and (shown["state"], shown["checking"]) == ("found", True)
    assert _ended(client) == ("none", None)
    assert len(model.specs) == 2


def test_a_check_applai_was_stopped_during_is_not_checked(
    opened: Open, microsoft: FakeMicrosoft, model: Model
):
    microsoft.mails.append(CALL)
    model.answers += [NOBODY, NOBODY]
    client = opened()
    _start(client)
    assert _ended(client) == ("none", None)
    model.at_work.acquire()
    with model.held():
        _start(client)
        assert model.at_work.acquire(timeout=20)
        assert _ended(opened()) == ("not_checked", None)  # applAI started again


@pytest.mark.parametrize(
    ("route", "body", "state"),
    [("sent", None, "sent"), ("drop", {"reasons": ["offer_closed"]}, "dropped")],
)
def test_a_check_that_ends_after_the_send_or_the_drop_stores_its_result_and_moves_nothing(
    opened: Open,
    microsoft: FakeMicrosoft,
    model: Model,
    engine: Engine,
    route: str,
    body: Any,
    state: str,
):
    microsoft.mails.append(CALL)
    model.answers += [_says()]
    client = opened()
    aid, url = _by_take_over(client, engine)
    assert model.at_work.acquire(timeout=20)
    _ended(client, url)
    model.answers += [NOBODY]
    with model.held():
        assert click(client, url, _page("Brightlake"), code_fill=True).status_code == 202
        assert model.at_work.acquire(timeout=20)
        api = "/api/browser/copilot" if route == "sent" else "/api/applications"
        here = EXTENSION if route == "sent" else {"Origin": "http://127.0.0.1"}
        assert client.post(f"{api}/{aid}/{route}", json=body, headers=here).status_code == 204
        assert _shown(client, url) is None
    for _ in range(400):
        if _row(engine, aid).company_contact_checked_at is not None:
            break
        time.sleep(0.02)
    row = _row(engine, aid)
    assert (row.state, row.company_contact) == (state, None)
    assert row.company_contact_checked_at == NOW.replace(tzinfo=None)


def test_take_over_ends_a_check_that_runs_then_checks_again(
    opened: Open, microsoft: FakeMicrosoft, model: Model, engine: Engine
):
    microsoft.mails.append(CALL)
    model.answers += [NOBODY, _says()]
    client = opened()
    aid = _start(client)
    assert model.at_work.acquire(timeout=20)
    _ended(client)
    model.answers.insert(0, NOBODY)
    model.go.clear()
    _start(client)
    assert model.at_work.acquire(timeout=20)
    assert copilot_post(client, aid, "take-over", {"tab_id": TAB}) == 204  # stop() lets it go
    assert _ended(client) == ("found", FOUND)
    with Session(engine) as session:
        outcomes = session.scalars(select(AgentRun.outcome).order_by(AgentRun.id)).all()
    assert outcomes == ["ok", "stopped", "ok"]


def test_take_over_during_a_slow_search_ends_the_check_at_its_next_request(
    opened: Open, microsoft: FakeMicrosoft, model: Model, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setattr(copilot_take_over, "WITHIN_S", 1.0)
    microsoft.mails += [_mail(f"Brightlake {n}", days=n) for n in range(1, 13)]  # six pages
    microsoft.search_takes_s = 0.4
    model.answers.append(NOBODY)
    client = opened()
    aid = _start(client)
    while not microsoft.searches:
        time.sleep(0.02)
    assert copilot_post(client, aid, "take-over", {"tab_id": TAB}) == 204
    assert _ended(client) == ("none", None)  # checked again, to the end
    assert (len(microsoft.searches), len(model.specs)) == (2, 1)


@pytest.mark.parametrize("mark", ["'", "\N{RIGHT SINGLE QUOTATION MARK}"])
def test_the_first_word_is_found_whichever_apostrophe_the_mail_writes(
    opened: Open, microsoft: FakeMicrosoft, model: Model, mark: str
):
    microsoft.mails.append(_mail(QUOTE, subject=f"Un poste chez L{mark}Atelier"))
    model.answers.append(_says())
    client = opened()
    _start(client, "L'Atelier Numérique")
    assert _ended(client)[0] == "possible"


def test_two_applications_started_at_once_at_one_company_get_their_own_result(
    opened: Open, microsoft: FakeMicrosoft, model: Model
):
    microsoft.mails.append(CALL)
    model.answers += [_says(), NOBODY]
    client = opened()
    with model.held(), ThreadPoolExecutor(2) as pool:
        list(pool.map(_start, [client] * 2, ["Brightlake"] * 2, ["one", "two"]))
        assert all(model.at_work.acquire(timeout=20) for _ in range(2))
    assert {_ended(client, _url(offer))[0] for offer in ("one", "two")} == {"found", "none"}


def test_checks_that_overlap_never_break_the_mailboxs_sign_in(
    candidate_dir: Path, microsoft: FakeMicrosoft
):
    microsoft.lifetime = 1  # each read signs in again, and writes the token cache
    signed_in_mailbox(candidate_dir, microsoft)

    def read(_: int) -> int:
        mailbox = Mailbox(candidate_dir, CLIENT_ID, microsoft.client)
        return len(list(mailbox.search(['"Brightlake"'], NOW)))

    with ThreadPoolExecutor(8) as pool:
        assert set(pool.map(read, range(80))) == {0}
