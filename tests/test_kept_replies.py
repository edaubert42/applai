"""Each reply of a company read in a mail is kept with its kind until the candidate clears it
(#1547), against a fake Graph and model, the real database and the real HTTP app."""

import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from fake_microsoft import NOW, FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from helpers import alembic_config
from reply_mails import (
    AT,
    PROPOSED,
    QUOTE,
    REFUSAL,
    STORED,
    agent_answer,
    application_of,
    changes_after_send,
    later_mail,
    mail_kinds_read,
    model_asked,
    read_the_replies,
    reply_mail,
    sent_application,
)
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, FailureKind, FakeBackend
from applai.app import create_app
from applai.models import Application, CompanyReply, Offer
from applai.watch.page.logos import LOGOS_DIR

YEAR = NOW.year + 1
START, LATER = f"{YEAR}-01-14T10:00", f"{YEAR}-01-15T14:00"
START_UTC, LATER_UTC = f"{START}:00Z", f"{LATER}:00Z"
SETS: dict[str, Any] = {"does": "sets", "starts": START, "time_zone": "UTC"}
MOVES: dict[str, Any] = SETS | {"does": "moves", "moved_from": START, "starts": LATER}
CANCELS: dict[str, Any] = SETS | {"does": "cancels"}


class Inbox:
    """The mailbox of a candidate with an application to Brindille."""

    def __init__(self, engine: Engine, data_dir: Path, microsoft: FakeMicrosoft, http: TestClient):
        self.engine, self.data_dir, self.microsoft, self.http = engine, data_dir, microsoft, http
        self.app_id = sent_application(engine, "Brindille", "Data Engineer")

    def scan(self, *answers: AgentResult | Exception) -> list[str]:
        return read_the_replies(self.engine, self.data_dir, self.microsoft, FakeBackend(answers))

    def receive(self) -> None:
        count = len(self.microsoft.mails)
        self.microsoft.mails.append(later_mail(PROPOSED, f"reply-{count + 1}", minutes=count))

    def read(
        self, kind: str, *others: int, sure: bool = True, quote: str = QUOTE, **meeting: Any
    ) -> None:
        """A mail comes and is read, the agent saying this of it."""
        self.receive()
        said = agent_answer(kind, [self.app_id, *others], sure, **meeting)
        assert self.scan(said.model_copy(update={"output": said.output | {"quote": quote}})) == []

    def replies(self) -> list[dict[str, Any]]:
        response = self.http.get("/api/replies")
        assert response.status_code == 200
        return response.json()

    def kinds(self) -> list[tuple[str, bool]]:
        return [(row["kind"], row["seen"]) for row in self.replies()]

    def mark(self, what: str, *ids: int) -> None:
        assert self.http.post(f"/api/replies/{what}", json={"ids": ids}).status_code == 204

    def answer(self, method: str, fact: str) -> None:
        """The candidate records the fact, or takes it back."""
        url = f"/api/applications/{self.app_id}/{fact}"
        assert self.http.request(method, url).status_code == 204


@pytest.fixture
def inbox(
    engine: Engine, tmp_path: Path, microsoft: FakeMicrosoft, client: TestClient
) -> Inbox:  # the real app on the same database
    return Inbox(engine, tmp_path, microsoft, client)


@pytest.mark.parametrize("kind", ["interview", "exchange", "refusal"])
def test_a_reply_is_listed_with_its_company_title_kind_sentence_and_date(inbox: Inbox, kind: str):
    inbox.read(kind)

    [row] = inbox.replies()
    offer = {"company": "Brindille", "title": "Data Engineer", "logo": None}
    said = {"kind": kind, "quote": QUOTE, "received_at": AT, "starts_at": None, "seen": False}
    assert row == {"id": row["id"], "application_id": inbox.app_id, **offer, **said}


@pytest.mark.parametrize(
    ("own", "shown"), [("brindille-own.png", "brindille-own.png"), (None, "brindille.png")]
)
def test_a_reply_has_its_offers_logo_else_the_one_kept_for_its_company(
    inbox: Inbox, own: str | None, shown: str
):
    with Session(inbox.engine) as session, session.begin():
        offer_id = session.get_one(Application, inbox.app_id).offer_id
        session.get_one(Offer, offer_id).logo = own
    (inbox.data_dir / LOGOS_DIR).mkdir(exist_ok=True)
    (inbox.data_dir / LOGOS_DIR / "brindille.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    inbox.read("exchange")

    assert [row["logo"] for row in inbox.replies()] == [shown]


@pytest.mark.parametrize("kind", ["interview", "exchange"])
def test_a_second_mail_adds_its_row_first_though_the_application_is_dated_already(
    inbox: Inbox, kind: str
):
    inbox.answer("POST", kind)  # the candidate's click dates it
    inbox.read(kind, quote="la première")
    inbox.read(kind, quote="la seconde")

    assert [row["quote"] for row in inbox.replies()] == ["la seconde", "la première"]
    assert inbox.kinds() == [(kind, False)] * 2


def test_an_interview_has_the_start_of_its_round_whichever_mail_made_it(inbox: Inbox):
    inbox.read("interview", **SETS)
    assert [row["starts_at"] for row in inbox.replies()] == [START_UTC]

    inbox.read("interview", **SETS)  # a reminder fills the same round
    inbox.read("interview", **MOVES)
    inbox.read("interview", **MOVES)  # the same move, told again
    inbox.read("interview")  # sets no meeting

    assert [row["starts_at"] for row in inbox.replies()] == [None, *[LATER_UTC] * 4]
    [round] = inbox.http.get(f"/api/applications/{inbox.app_id}/rounds").json()

    inbox.answer("DELETE", f"rounds/{round['id']}")

    assert [row["starts_at"] for row in inbox.replies()] == [None] * 5


def test_a_mail_that_leaves_a_doubt_on_its_round_is_kept_without_a_start(inbox: Inbox):
    inbox.read("interview", **SETS)
    inbox.read("interview", **dict(SETS, starts=LATER))
    inbox.read("interview", does="moves")  # which of the two?

    assert [row["starts_at"] for row in inbox.replies()] == [None, LATER_UTC, START_UTC]


@pytest.mark.parametrize(("sure", "meeting"), [(False, SETS), (True, CANCELS)])
def test_a_doubtful_or_cancelled_invitation_is_kept_as_an_exchange(
    inbox: Inbox, sure: bool, meeting: dict[str, str]
):
    inbox.read("interview", **SETS)
    inbox.read("interview", sure=sure, **meeting)

    row, _ = inbox.replies()
    assert (row["kind"], row["starts_at"]) == ("exchange", None)


def test_a_doubtful_refusal_is_a_probable_one_on_each_sent_application_it_names(inbox: Inbox):
    other = sent_application(inbox.engine, "Brindille", "Analytics Engineer")
    validated = sent_application(inbox.engine, "Brindille", "Analyst", state="validated")
    inbox.read("refusal", other, validated)

    found = [(row["application_id"], row["kind"]) for row in inbox.replies()]
    assert sorted(found) == [(id, "probable_refusal") for id in (inbox.app_id, other)]


@pytest.mark.parametrize(
    ("kind", "sure"), [("acknowledgment", True), ("other", True), ("exchange", False)]
)
def test_a_mail_that_records_no_reply_adds_none(inbox: Inbox, kind: str, sure: bool):
    inbox.read(kind, sure=sure)

    assert inbox.replies() == [] and len(mail_kinds_read(inbox.engine)) == 1


def test_a_failed_agent_run_adds_no_row_and_the_next_run_adds_one(inbox: Inbox):
    inbox.receive()

    assert len(inbox.scan(AgentError("mail_reply", FailureKind.API_ERROR))) == 1
    assert inbox.replies() == []

    assert inbox.scan(agent_answer("exchange", [inbox.app_id])) == []
    assert inbox.scan() == []
    assert inbox.kinds() == [("exchange", False)]


def test_a_reply_read_again_once_its_application_is_sent_is_kept_once(
    engine: Engine, tmp_path: Path, microsoft: FakeMicrosoft, client: TestClient
):
    microsoft.mails.append(reply_mail(REFUSAL))
    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([])) == []
    app_id = sent_application(engine, "Brindille", "Data Engineer", state="validated")
    assert client.get("/api/replies").json() == []
    assert client.post(f"/api/applications/{app_id}/sent").status_code == 204
    backend = FakeBackend([agent_answer("refusal", [app_id])])

    for _ in range(2):
        assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert [row["kind"] for row in client.get("/api/replies").json()] == ["refusal"]


@pytest.mark.parametrize(
    ("kind", "sure"),
    [("interview", True), ("exchange", True), ("refusal", True), ("refusal", False)],
)
def test_two_overlapping_runs_keep_the_mail_once(inbox: Inbox, kind: str, sure: bool):
    inbox.receive()
    _overlapping(inbox, 2, agent_answer(kind, [inbox.app_id], sure))()

    assert inbox.kinds() == [(kind if sure else "probable_refusal", False)]
    assert mail_kinds_read(inbox.engine) == [("reply-1", "reply")]


def test_a_slower_run_after_the_candidates_undo_brings_no_row_back(inbox: Inbox):
    inbox.receive()
    finish = _overlapping(inbox, 1, agent_answer("interview", [inbox.app_id]))
    assert inbox.scan(agent_answer("interview", [inbox.app_id])) == []
    inbox.answer("DELETE", "interview")
    finish()

    assert inbox.replies() == []


def _overlapping(inbox: Inbox, runs: int, answer: AgentResult):
    """Runs that all wait for the model on the mail, and what lets them write."""
    hold = threading.Event()
    backend = FakeBackend([answer] * runs, hold=hold)
    args = (inbox.engine, inbox.data_dir, inbox.microsoft, backend)
    threads = [threading.Thread(target=read_the_replies, args=args) for _ in range(runs)]
    for thread in threads:
        thread.start()
    model_asked(backend, runs)

    def finish() -> None:
        hold.set()
        for thread in threads:
            thread.join(30)

    return finish


def test_seen_and_clear_change_the_rows_named_alone_and_move_no_application(inbox: Inbox):
    inbox.read("exchange")
    inbox.read("refusal", sure=False)
    listed = [row["id"] for row in inbox.replies()]
    board = inbox.http.get("/api/applications").json()
    inbox.read("interview")  # arrived since the list was read

    inbox.mark("seen", *listed)

    assert inbox.kinds() == [("interview", False), ("probable_refusal", True), ("exchange", True)]
    inbox.mark("clear", listed[1])
    assert inbox.kinds() == [("interview", False), ("probable_refusal", True)]
    inbox.mark("clear", listed[1])  # again: nothing more
    assert inbox.kinds() == [("interview", False), ("probable_refusal", True)]
    assert changes_after_send(inbox.engine, inbox.app_id) == []
    assert application_of(inbox.engine, inbox.app_id).refusal_quote == QUOTE
    inbox.answer("DELETE", "interview")
    assert inbox.http.get("/api/applications").json() == board


@pytest.mark.parametrize("what", ["seen", "clear"])
def test_an_unknown_id_or_one_of_another_user_changes_nothing(inbox: Inbox, what: str):
    inbox.read("exchange")
    said = {"kind": "exchange", "quote": QUOTE, "received_at": STORED}
    with Session(inbox.engine) as session, session.begin():
        theirs = CompanyReply(user_id=2, application_id=inbox.app_id, **said)
        session.add(theirs)
        session.flush()
        other_id = theirs.id

    inbox.mark(what, 999, other_id)

    assert inbox.kinds() == [("exchange", False)]
    with Session(inbox.engine) as session:
        theirs = session.get_one(CompanyReply, other_id)
        assert (theirs.seen_at, theirs.cleared_at) == (None, None)


def test_the_id_of_a_reply_taken_away_is_never_given_to_a_later_one(inbox: Inbox):
    inbox.read("exchange")
    [gone] = inbox.replies()
    inbox.answer("DELETE", "exchange")
    inbox.read("interview")

    inbox.mark("clear", gone["id"])  # from a page still showing it

    assert inbox.kinds() == [("interview", False)]


def test_a_probable_refusal_the_candidate_confirms_becomes_a_refusal_seen_on_it_alone(
    inbox: Inbox,
):
    other = sent_application(inbox.engine, "Brindille", "Analytics Engineer")
    inbox.read("exchange")
    inbox.read("refusal", other, sure=False)

    inbox.answer("POST", "refusal")

    found = {(row["application_id"], row["kind"], row["seen"]) for row in inbox.replies()}
    assert found == {
        (inbox.app_id, "refusal", True),
        (inbox.app_id, "exchange", False),
        (other, "probable_refusal", False),
    }


def test_a_sure_refusal_read_later_settles_the_probable_one_not_seen_yet(inbox: Inbox):
    inbox.read("refusal", sure=False)
    inbox.read("refusal")

    assert inbox.kinds() == [("refusal", False), ("refusal", False)]
    assert changes_after_send(inbox.engine, inbox.app_id) == [("sent", "refused", "watch")]


@pytest.mark.parametrize("fact", ["interview", "exchange", "refusal"])
def test_what_the_candidate_undoes_takes_its_rows_away_and_leaves_the_others(
    inbox: Inbox, fact: str
):
    other = sent_application(inbox.engine, "Brindille", "Analytics Engineer")
    inbox.receive()
    assert inbox.scan(agent_answer("exchange", [other])) == []
    inbox.read("interview", **SETS)
    inbox.read("exchange")
    inbox.read("exchange")
    if fact == "refusal":
        inbox.read("refusal", sure=False)
        inbox.read("refusal")

    inbox.answer("DELETE", fact)

    left = {(row["application_id"], row["kind"]) for row in inbox.replies()}
    kept = {"interview", "exchange"} - {fact}
    assert left == {(other, "exchange"), *((inbox.app_id, kind) for kind in kept)}


def test_the_routes_of_the_header_s_old_notice_of_refusals_are_gone(inbox: Inbox):
    inbox.read("refusal", sure=False)
    seen = {"received_at": AT}
    url = f"/api/applications/{inbox.app_id}/refusal/seen"

    assert inbox.http.get("/api/refusals/unseen").status_code == 404
    assert inbox.http.post(url, json=seen).status_code == 404
    assert inbox.kinds() == [("probable_refusal", False)]


@pytest.mark.parametrize("status", ["cancelled", "done"])
def test_an_interview_s_card_has_no_start_once_its_round_is_cancelled(inbox: Inbox, status: str):
    inbox.read("interview", **SETS)
    [round] = inbox.http.get(f"/api/applications/{inbox.app_id}/rounds").json()
    url = f"/api/applications/{inbox.app_id}/rounds/{round['id']}"

    assert inbox.http.patch(url, json={"status": status}).status_code == 204

    starts = None if status == "cancelled" else START_UTC
    assert [row["starts_at"] for row in inbox.replies()] == [starts]


def test_the_migration_copies_the_refusals_not_seen_yet_and_changes_no_application(
    data_dir: Path, engine: Engine
):
    states = {"Sure": "refused", "Probable": "sent", "Seen": "refused"}
    states |= {"Clicked, no mail": "refused", "Waiting": "sent"}
    ids = [sent_application(engine, "Brindille", title, state) for title, state in states.items()]
    with Session(engine) as session, session.begin():
        for id in ids[:3]:
            told = session.get_one(Application, id)
            told.refusal_quote, told.refusal_received_at = QUOTE, STORED
        session.get_one(Application, ids[2]).refusal_seen_at = STORED
    with engine.begin() as connection:
        command.downgrade(alembic_config(connection), "0089")
    before = _applications(data_dir)

    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with TestClient(app, base_url="http://127.0.0.1") as client:
        found = client.get("/api/replies").json()

    assert [(r["application_id"], r["kind"], r["seen"]) for r in found] == [
        (ids[1], "probable_refusal", False),
        (ids[0], "refusal", False),
    ]
    assert {(row["quote"], row["received_at"]) for row in found} == {(QUOTE, AT)}
    after = _applications(data_dir)  # with the columns of the migrations after it
    assert [{key: row[key] for key in before[0]} for row in after] == before


def _applications(data_dir: Path) -> list[dict[str, Any]]:
    with closing(sqlite3.connect(data_dir / "applai.db")) as database:
        database.row_factory = sqlite3.Row
        return [dict(row) for row in database.execute("SELECT * FROM applications ORDER BY id")]
