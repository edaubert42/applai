"""The prep sheet of an interview round (#1508): prepared once by itself, every sentence about the
candidate citing a fact, a gap said as a gap. Real SQLite, app and files; the model is faked."""

import json
import threading
from collections.abc import Generator
from concurrent.futures import Future, ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from typing import Any, get_args

import pytest
from fake_microsoft import CLIENT_ID, NOW, FakeMicrosoft, signed_in_mailbox
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from helpers import client_with
from reply_mails import agent_answer, board_row, later_mail, mark_sent, sent_application
from reply_mails import rounds_of as _rounds
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from text_pdf import text_pdf

from applai import rounds
from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.app import create_app
from applai.models import Application, DraftAnswer, Offer, SendCorrection
from applai.pipeline.scan import run_scan
from applai.texts.prep_sheet import KINDS
from applai.watch.scan import Watch

DESCRIPTION = "Pipelines de données en temps réel pour nos entrepôts. Vous encadrez une équipe."
FACTS = {
    "F2": "Cut the nightly pipeline at Ventolune Énergie from 6 hours to 40 minutes with"
    " incremental loads.",
    "F4": "Has led a team of three engineers at Ventolune Énergie since 2025.",
}
SHEET: dict[str, Any] = {
    "checks": "Votre façon de résoudre un problème de données.",
    "requirements": [
        {
            "requirement": "Pipelines de données",
            "sentences": [{"text": "Traitement passé de 6 heures à 40 minutes.", "facts": ["F2"]}],
        },
        {"requirement": "Données en temps réel", "to_confirm": []},
        {"requirement": "Encadrer une équipe", "to_confirm": ["F4"]},
    ],
    "questions": [
        {"question": "Décrivez un pipeline dont vous êtes fière.", "facts": ["F2"]},
        {"question": "Que savez-vous des données en temps réel ?", "facts": []},
    ],
    "to_ask": ["Qui utilise les prévisions aujourd'hui ?"],
}
STORED = SHEET | {"kind": "technical", "facts": FACTS}
NEWER = SHEET | {"checks": "Ce que vous avez construit vous-même."}
TIMEOUT = AgentError("prep_sheet", FailureKind.TIMEOUT)


def _result(output: dict[str, Any]) -> AgentResult:
    return AgentResult(output=output, usage=Usage(model="claude-opus-5-6", cost_usd=0.2))


@pytest.fixture
def data_dir(profiled_dir: Path) -> Path:
    return profiled_dir


@pytest.fixture
def app_id(engine: Engine) -> int:
    return _application(engine, "Brindille")


def _application(
    engine: Engine, company: str, description: str | None = DESCRIPTION, **states: str
) -> int:
    id = sent_application(engine, company, "Data Engineer", **states)
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, id).offer_id
        session.get_one(Offer, offer_id).description = description
    return id


def _url(app_id: int, round_id: int | None = None, end: str = "") -> str:
    return f"/api/applications/{app_id}/rounds" + (f"/{round_id}{end}" if round_id else "")


def _add(client: TestClient, app_id: int, **values: Any) -> int:
    empty = {"starts_at": None, "ends_at": None, "person": None, "link": None}
    body = {"kind": "technical", "status": "planned", **empty, **values}
    return client.post(_url(app_id), json=body).status_code


def _patch(client: TestClient, app_id: int, id: int, **changes: Any) -> int:
    return client.patch(_url(app_id, id), json=changes).status_code


def _again(client: TestClient, app_id: int, id: int) -> int:
    return client.post(_url(app_id, id, "/prep-sheet")).status_code


def _prep(client: TestClient, app_id: int) -> tuple[Any, str | None, bool]:
    """The one round's sheet, why the last one failed, and whether one is being prepared."""
    [round] = _rounds(client, app_id)
    return round["prep_sheet"], round["prep_error"], round["preparing"]


def _runs(client: TestClient, app_id: int) -> list[tuple[str, str]]:
    steps = client.get(f"/api/applications/{app_id}/trace").json()["steps"]
    return [(step["agent"], step["outcome"]) for step in steps if step["kind"] == "run"]


@contextmanager
def _held(backend: FakeBackend, hold: threading.Event, call: Any) -> Generator[Future[int]]:
    """call goes on in a thread, its run waiting for the model, until the block ends."""
    backend.started.clear()
    hold.clear()
    with ThreadPoolExecutor() as pool:
        going = pool.submit(call)
        try:
            assert backend.started.wait(10)
            yield going
        finally:
            hold.set()


def test_a_planned_round_gets_its_sheet_by_itself_once(engine: Engine, data_dir: Path, app_id: int):
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, app_id)
        application.company_facts = [
            {"text": "Brindille prévoit ses tournées.", "quote": "…", "url": "https://example.org"}
        ]
        for index, (label, text) in enumerate(
            [("Pourquoi nous ?", "Vos tournées."), ("CDI ?", "")]
        ):
            session.add(
                DraftAnswer(
                    user_id=1,
                    application_id=app_id,
                    kind="question",
                    field_index=index,
                    label=label,
                    sentences=[],
                    text=text,
                )
            )
        for filled, sent in [("Vos tournées.", "Vos entrepôts."), ("06 00 00 00 00", "")]:
            session.add(
                SendCorrection(
                    user_id=1,
                    application_id=app_id,
                    label="Pourquoi nous ?",
                    filled=filled,
                    sent=sent,
                )
            )
    backend = FakeBackend([_result(SHEET)])
    with client_with(data_dir, backend) as client:
        assert _add(client, app_id, person="Alix Exemple", starts_at="2027-01-14T09:00:00Z") == 204

        assert _prep(client, app_id) == (STORED, None, False)
        assert _runs(client, app_id) == [("prep_sheet", "ok")]
        # Its date changes, then it is done and undone: the sheet stays, no other is prepared.
        [round] = _rounds(client, app_id)
        for changes in ({"starts_at": "2027-01-15T09:00:00Z"}, {"status": "done"}):
            assert _patch(client, app_id, round["id"], **changes) == 204
            assert _prep(client, app_id) == (STORED, None, False)
        assert _patch(client, app_id, round["id"], status="planned") == 204
        assert _prep(client, app_id) == (STORED, None, False)

    [spec] = backend.specs
    assert (spec.name, spec.model) == ("prep_sheet", "claude-opus-5-6")
    sent = json.loads(spec.input)
    assert sent["offer"] == {
        "title": "Data Engineer",
        "company": "Brindille",
        "description": DESCRIPTION,
    }
    assert sent["round"] == {
        "kind": "technical",
        "about": KINDS["technical"],
        "starts_at": "2027-01-14T09:00:00",
        "person": "Alix Exemple",
    }
    # The texts, one the candidate changed in the tab too; a phone number changed there is no text.
    assert sent["texts_sent"] == [{"label": "Pourquoi nous ?", "text": "Vos tournées."}]
    assert sent["changed_before_sending"] == [
        {"label": "Pourquoi nous ?", "filled": "Vos tournées.", "sent": "Vos entrepôts."}
    ]
    assert sent["company_facts"] == ["Brindille prévoit ses tournées."]
    # What it may state, and apart what is to confirm; never the forbidden F5.
    assert [fact["id"] for fact in sent["facts"]] == ["F1", "F2", "F3"]
    assert sent["facts_to_confirm"] == [{"id": "F4", "text": FACTS["F4"]}]


@pytest.mark.parametrize("filled", ["Vos tournées. Vos données.", "Vos tournées.Vos données."])
def test_a_text_changed_in_the_tab_is_told_though_the_form_lost_its_line_break(
    engine: Engine, data_dir: Path, app_id: int, filled: str
):
    ids = {"user_id": 1, "application_id": app_id}
    label = "Pourquoi nous ?"
    with Session(engine) as session, session.begin():
        text = "Vos tournées.\nVos données."
        session.add(
            DraftAnswer(**ids, kind="question", field_index=0, label=label, sentences=[], text=text)
        )
        session.add(SendCorrection(**ids, label=label, filled=filled, sent="Vos entrepôts."))
    backend = FakeBackend([_result(SHEET)])
    with client_with(data_dir, backend) as client:
        assert _add(client, app_id) == 204

    changed = json.loads(backend.specs[0].input)["changed_before_sending"]
    assert changed == [{"label": label, "filled": filled, "sent": "Vos entrepôts."}]


def test_a_round_planned_again_by_replacing_it_gets_its_sheet(data_dir: Path, app_id: int):
    backend = FakeBackend([_result(SHEET)])
    with client_with(data_dir, backend) as client:
        assert _add(client, app_id, status="done") == 204
        id = _rounds(client, app_id)[0]["id"]
        empty = {"starts_at": None, "ends_at": None, "person": None, "link": None}
        body = {"kind": "technical", "status": "planned", **empty}

        assert client.put(_url(app_id, id), json=body).status_code == 204

        assert _prep(client, app_id) == (STORED, None, False)


def test_of_an_application_sent_outside_applai_it_reads_what_was_kept(
    engine: Engine, data_dir: Path, app_id: int
):
    kept = data_dir / "applications" / str(app_id) / "sent"
    kept.mkdir(parents=True)
    (kept / "cover_letter.pdf").write_bytes(text_pdf("Votre plateforme m'attire."))
    answers = {"questions": [{"label": "Pourquoi ?", "answer": "Vos données."}], "notes": ["Privé"]}
    (kept / "answers.json").write_text(json.dumps(answers))
    backend = FakeBackend([_result(SHEET)])
    with client_with(data_dir, backend) as client:
        assert _add(client, app_id) == 204

    sent = json.loads(backend.specs[0].input)
    assert sent["texts_sent"] == [
        {"label": "Pourquoi ?", "text": "Vos données."},
        {"label": "cover_letter", "text": "Votre plateforme m'attire."},
    ]
    assert "Privé" not in backend.specs[0].input
    assert "company_facts" not in sent and "changed_before_sending" not in sent


def test_the_agent_is_told_what_each_kind_of_round_checks(data_dir: Path, app_id: int):
    kinds = get_args(rounds.Kind)
    backend = FakeBackend([_result(SHEET)] * len(kinds))
    with client_with(data_dir, backend) as client:
        for kind in kinds:
            assert _add(client, app_id, kind=kind) == 204
        assert [round["prep_sheet"]["kind"] for round in _rounds(client, app_id)] == list(kinds)

    about = [json.loads(spec.input)["round"]["about"] for spec in backend.specs]
    assert len(set(about)) == len(kinds)
    assert "no technical question" in about[0]


def _with(path: tuple[str | int, ...], value: Any) -> dict[str, Any]:
    """SHEET with value at path."""
    sheet = deepcopy(SHEET)
    at: Any = sheet
    for key in path[:-1]:
        at = at[key]
    at[path[-1]] = value
    return sheet


CITED = ("requirements", 0, "sentences", 0, "facts")
GAP = ("requirements", 1, "to_confirm")
GAPS_ONLY = SHEET | {"requirements": SHEET["requirements"][1:], "questions": SHEET["questions"][1:]}


@pytest.mark.parametrize(
    ("output", "error", "outcome"),
    [
        (_with(CITED, []), "schema_mismatch", "schema_mismatch"),
        (_with(CITED, ["F5"]), "prep_sheet_refused: a sentence cites #F5", "prep_sheet_refused"),
        (_with(CITED, ["F4"]), "prep_sheet_refused: a sentence cites #F4", "prep_sheet_refused"),
        (_with(CITED, ["F2", "F9"]), "prep_sheet_refused: a sentence", "prep_sheet_refused"),
        (_with(("questions", 1, "facts"), ["F4"]), "prep_sheet_refused: ", "prep_sheet_refused"),
        (_with(GAP, ["F2"]), "prep_sheet_refused: #F2", "prep_sheet_refused"),
        (_with(GAP, ["F5"]), "prep_sheet_refused: #F5", "prep_sheet_refused"),
        # A company fact, which a cover letter may cite, says nothing about the candidate.
        (_with(CITED, ["F2", "C1"]), "prep_sheet_refused: a sentence", "prep_sheet_refused"),
        (_with(GAP, ["C1"]), "prep_sheet_refused: #C1", "prep_sheet_refused"),
        (GAPS_ONLY, "prep_sheet_refused: it cites no fact", "prep_sheet_refused"),
        # A requirement is matched or a gap: neither is no sheet, nor is one with nothing in it.
        (_with(("requirements", 0), {"requirement": "SQL"}), "schema_mismatch", "schema_mismatch"),
        (_with(("requirements",), []), "schema_mismatch", "schema_mismatch"),
        (TIMEOUT, "timeout", "timeout"),
        (RuntimeError("boom"), "unexpected", "unexpected"),
    ],
    ids=[
        "uncited",
        "forbidden",
        "to-confirm",
        "unknown",
        "question",
        "gap-true",
        "gap-forbidden",
        "company",
        "gap-company",
        "nothing-cited",
        "neither",
        "empty",
        "timeout",
        "crash",
    ],
)
def test_a_failed_or_refused_run_is_said_in_the_tab_and_the_trace_and_a_retry_is_safe(
    data_dir: Path, app_id: int, output: dict[str, Any] | Exception, error: str, outcome: str
):
    failing = output if isinstance(output, Exception) else _result(output)
    backend = FakeBackend([failing, _result(SHEET), failing])
    with client_with(data_dir, backend) as client:
        assert _add(client, app_id) == 204

        sheet, said, preparing = _prep(client, app_id)
        assert (sheet, preparing) == (None, False)
        assert said is not None and said.startswith(error)
        assert _runs(client, app_id) == [("prep_sheet", outcome)]
        [round] = _rounds(client, app_id)
        assert round["status"] == "planned"

        # Nothing tries again by itself; the candidate does, and a success clears the failure.
        assert _patch(client, app_id, round["id"], person="Alix Exemple") == 204
        assert len(backend.specs) == 1
        assert _again(client, app_id, round["id"]) == 202
        assert _prep(client, app_id) == (STORED, None, False)
        # One that fails after it leaves it, and says so.
        assert _again(client, app_id, round["id"]) == 202
        assert _prep(client, app_id) == (STORED, said, False)


def test_with_no_offer_text_or_no_profile_no_agent_runs_and_the_tab_says_why(
    engine: Engine, data_dir: Path, app_id: int
):
    backend = FakeBackend([])
    silent = _application(engine, "Pivoine Analytics", description=" ")
    with client_with(data_dir, backend) as client:
        assert _add(client, silent) == 204
        assert _prep(client, silent) == (None, "prep_sheet_no_description", False)

        (data_dir / "profile.yaml").write_text("facts: [")
        assert _add(client, app_id) == 204
        sheet, error, _ = _prep(client, app_id)
        assert sheet is None and error is not None and "profile refused" in error
    assert backend.specs == []


def test_the_old_sheet_stays_until_the_new_one_is_ready(data_dir: Path, app_id: int):
    hold = threading.Event()
    hold.set()
    backend = FakeBackend([_result(SHEET), _result(NEWER)], hold)
    with client_with(data_dir, backend) as client:
        assert _add(client, app_id) == 204
        id = _rounds(client, app_id)[0]["id"]
        with _held(backend, hold, lambda: _again(client, app_id, id)) as going:
            sheet, _, preparing = _prep(client, app_id)
            assert (sheet, preparing) == (STORED, True)
            assert board_row(client, app_id)[1]["running"] == "prep_sheet"
            assert _patch(client, app_id, id, kind="team", person="Noa Exemple") == 204

        assert going.result() == 202
        [round] = _rounds(client, app_id)
        # What was typed meanwhile stays, and the sheet says the kind it was written for.
        assert (round["kind"], round["person"]) == ("team", "Noa Exemple")
        assert round["prep_sheet"] == NEWER | {"kind": "technical", "facts": FACTS}
        assert (round["prep_error"], round["preparing"]) == (None, False)


def test_two_overlapping_starts_make_one_sheet_and_two_rounds_one_each(data_dir: Path, app_id: int):
    hold = threading.Event()
    backend = FakeBackend([_result(SHEET), _result(NEWER)], hold)
    with client_with(data_dir, backend) as client:
        with _held(backend, hold, lambda: _add(client, app_id)):
            id = _rounds(client, app_id)[0]["id"]
            assert _again(client, app_id, id) == 409
            assert _patch(client, app_id, id, status="done") == 204
            assert _patch(client, app_id, id, status="planned") == 204  # by itself neither
            assert len(backend.specs) == 1
            with ThreadPoolExecutor() as pool:  # another round of the application is not kept out
                other = pool.submit(_add, client, app_id, kind="final")
                hold.set()
                assert other.result() == 204

        sheets = [round["prep_sheet"] for round in _rounds(client, app_id)]
        assert [sheet["kind"] for sheet in sheets] == ["technical", "final"]
        assert len(backend.specs) == 2


@pytest.mark.parametrize("status", ["done", "cancelled"])
def test_a_round_not_planned_gets_no_sheet_until_it_is_planned(
    data_dir: Path, app_id: int, status: str
):
    backend = FakeBackend([_result(SHEET)])
    with client_with(data_dir, backend) as client:
        assert _add(client, app_id, status=status) == 204
        id = _rounds(client, app_id)[0]["id"]
        assert _again(client, app_id, id) == 409
        assert (_prep(client, app_id), backend.specs) == ((None, None, False), [])

        assert _patch(client, app_id, id, status="planned") == 204
        assert _prep(client, app_id) == (STORED, None, False)


@pytest.mark.parametrize("meanwhile", ["done", "cancelled", "refused", "archived", "deleted"])
@pytest.mark.parametrize("result", [_result(SHEET), TIMEOUT], ids=["ready", "failed"])
def test_a_run_that_ends_after_its_round_or_application_stores_nothing(
    data_dir: Path, app_id: int, meanwhile: str, result: AgentResult | Exception
):
    hold = threading.Event()
    end = "archive" if meanwhile == "archived" else "refusal"
    closing = f"/api/applications/{app_id}/{end}"
    backend = FakeBackend([result, _result(SHEET)], hold)
    with client_with(data_dir, backend) as client:
        with _held(backend, hold, lambda: _add(client, app_id)) as going:
            id = _rounds(client, app_id)[0]["id"]
            if meanwhile in ("refused", "archived"):
                assert client.post(closing, json={"reasons": []}).status_code == 204
            elif meanwhile == "deleted":
                assert client.delete(_url(app_id, id)).status_code == 204
            else:
                assert _patch(client, app_id, id, status=meanwhile) == 204
        assert going.result() == 204

        if meanwhile == "deleted":
            assert _rounds(client, app_id) == []
            assert _again(client, app_id, id) == 404
            return
        assert _prep(client, app_id) == (None, None, False)
        assert _again(client, app_id, id) == 409
        assert len(backend.specs) == 1
        # Back to planned, the round gets its first sheet; an undo leaves it to the click.
        if meanwhile in ("refused", "archived"):
            assert client.delete(closing).status_code == 204
            assert _prep(client, app_id) == (None, None, False)
            assert _again(client, app_id, id) == 202
        else:
            assert _patch(client, app_id, id, status="planned") == 204
        assert _prep(client, app_id) == (STORED, None, False)


def test_a_sheet_lost_to_a_restart_reads_as_not_prepared_and_only_the_candidate_asks_again(
    data_dir: Path, app_id: int
):
    hold = threading.Event()
    lost, after = FakeBackend([TIMEOUT], hold), FakeBackend([_result(SHEET)])
    with (
        client_with(data_dir, lost) as client,
        _held(lost, hold, lambda: _add(client, app_id)),
        client_with(data_dir, after) as restarted,  # applAI starts again on the same data
    ):
        assert _prep(restarted, app_id) == (None, "interrupted", False)
        assert _runs(restarted, app_id) == [("prep_sheet", "interrupted")]
        assert after.specs == []

        assert _again(restarted, app_id, _rounds(restarted, app_id)[0]["id"]) == 202
        assert _prep(restarted, app_id) == (STORED, None, False)


def test_without_the_watch_the_round_is_stored_and_a_sheet_asked_for_is_refused(
    data_dir: Path, app_id: int
):
    with client_with(data_dir) as client:
        assert _add(client, app_id) == 204
        assert _again(client, app_id, _rounds(client, app_id)[0]["id"]) == 503
        assert _prep(client, app_id) == (None, None, False)


def test_a_refused_sheet_does_not_blame_the_claude_login_in_settings(data_dir: Path, app_id: int):
    with client_with(data_dir, FakeBackend([_result(GAPS_ONLY)])) as client:
        assert _add(client, app_id) == 204

        agents = client.get("/api/services").json()["agents"]
        assert next(a["hint"] for a in agents if a["id"] == "prep_sheet") == "prep_sheet_refused"


DAY, NEXT_DAY = f"{NOW.year + 1}-01-14", f"{NOW.year + 1}-01-15"
FROM_MAIL = STORED | {"kind": "other"}  # the kind of a round a mail adds


class SheetsHeld(FakeBackend):
    """Prep sheets wait for hold; the mails are read at once."""

    def __init__(self, results: list[AgentResult | Exception]) -> None:
        super().__init__(results)
        self.asked, self.hold = threading.Event(), threading.Event()

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "prep_sheet":
            self.asked.set()
            assert self.hold.wait(10)
        return super().run(spec)


class Mailbox:
    """The app on the candidate's data, and the scans that read their mails with its agents."""

    def __init__(self, engine: Engine, data_dir: Path, microsoft: FakeMicrosoft, state: str):
        self.engine, self.data_dir, self.microsoft = engine, data_dir, microsoft
        # Its offer is accepted: a scan has nothing left to do of it.
        self.app_id = _application(engine, "Brindille", state=state, offer_state="accepted")
        signed_in_mailbox(data_dir, microsoft)

    def receive(self) -> None:
        count = len(self.microsoft.mails) + 1
        self.microsoft.mails.append(later_mail("Brindille : entretien", f"reply-{count}", count))

    def says(self, does: str, **meeting: str) -> AgentResult:
        return agent_answer("interview", [self.app_id], True, does=does, **meeting)

    @contextmanager
    def app(self, backend: FakeBackend) -> Generator[TestClient]:
        http, runner = self.microsoft.client, AgentRunner(backend)
        self.watch = Watch(http, runner, CLIENT_ID)
        # The scan the app starts by itself reads no mailbox: only scan() does.
        watch = Watch(http, runner, None)
        app = create_app(self.data_dir, frontend_dir=self.data_dir / "none", watch=watch)
        with TestClient(app, base_url="http://127.0.0.1") as client:
            yield client

    def scan(self) -> list[str]:
        return run_scan(self.engine, self.data_dir, self.watch).errors


@pytest.fixture
def mailbox(engine: Engine, data_dir: Path, microsoft: FakeMicrosoft) -> Mailbox:
    return Mailbox(engine, data_dir, microsoft, "sent")


def test_a_round_a_mail_adds_gets_its_sheet_once(mailbox: Mailbox):
    app_id = mailbox.app_id
    moved = mailbox.says("moves", starts=NEXT_DAY, moved_from=DAY)
    cancelled = mailbox.says("cancels", starts=NEXT_DAY)
    backend = FakeBackend([mailbox.says("sets", starts=DAY), _result(SHEET), moved, cancelled])
    with mailbox.app(backend) as client:
        for _ in range(3):  # the round moves, then is cancelled: the sheet stays, no other is made
            mailbox.receive()
            assert mailbox.scan() == []
            assert _prep(client, app_id) == (FROM_MAIL, None, False)

        assert _rounds(client, app_id)[0]["status"] == "cancelled"
        read = ("mail_reply", "ok")
        assert _runs(client, app_id) == [read, ("prep_sheet", "ok"), read, read]
    assert json.loads(backend.specs[1].input)["round"]["starts_at"] == DAY


def test_a_failed_sheet_of_a_mails_round_is_said_and_stops_neither_the_scan_nor_a_retry(
    mailbox: Mailbox,
):
    app_id, invited = mailbox.app_id, mailbox.says("sets", starts=DAY)
    backend = FakeBackend([invited, TIMEOUT, invited, _result(SHEET)])
    mailbox.receive()
    mailbox.receive()  # the reminder of the same meeting, read by the same scan
    with mailbox.app(backend) as client:
        assert mailbox.scan() == []
        assert mailbox.scan() == []

        assert _prep(client, app_id) == (None, "timeout", False)
        read = ("mail_reply", "ok")  # and nothing tried again by itself
        assert _runs(client, app_id) == [read, ("prep_sheet", "timeout"), read]
        assert _again(client, app_id, _rounds(client, app_id)[0]["id"]) == 202
        assert _prep(client, app_id) == (FROM_MAIL, None, False)


def test_a_click_while_a_mails_round_gets_its_sheet_starts_no_other(mailbox: Mailbox):
    app_id = mailbox.app_id
    backend = SheetsHeld([mailbox.says("sets", starts=DAY), _result(SHEET)])
    mailbox.receive()
    with mailbox.app(backend) as client, ThreadPoolExecutor() as pool:
        scanning = pool.submit(mailbox.scan)
        try:
            assert backend.asked.wait(10)
            assert _prep(client, app_id) == (None, "interrupted", True)
            assert _again(client, app_id, _rounds(client, app_id)[0]["id"]) == 409
        finally:
            backend.hold.set()

        assert scanning.result() == []
        assert _prep(client, app_id) == (FROM_MAIL, None, False)
        assert len(backend.specs) == 2


def test_a_mails_round_of_an_application_not_marked_sent_gets_its_sheet_from_the_click(
    engine: Engine, data_dir: Path, microsoft: FakeMicrosoft
):
    mailbox = Mailbox(engine, data_dir, microsoft, "validated")
    app_id = mailbox.app_id
    backend = FakeBackend([mailbox.says("sets", starts=DAY), _result(SHEET)])
    mailbox.receive()
    with mailbox.app(backend) as client:
        assert mailbox.scan() == []
        assert len(backend.specs) == 1
        mark_sent(engine, app_id)

        assert _prep(client, app_id) == (None, None, False)
        assert _again(client, app_id, _rounds(client, app_id)[0]["id"]) == 202
        assert _prep(client, app_id) == (FROM_MAIL, None, False)


def test_a_mails_round_on_an_archived_application_is_recorded_with_no_sheet(mailbox: Mailbox):
    app_id = mailbox.app_id
    backend = FakeBackend([mailbox.says("sets", starts=DAY)])
    mailbox.receive()
    with mailbox.app(backend) as client:
        archive = client.post(f"/api/applications/{app_id}/archive", json={"reasons": []})
        assert archive.status_code == 204

        assert mailbox.scan() == []

        assert _prep(client, app_id) == (None, None, False)
        assert (board_row(client, app_id)[0], len(backend.specs)) == ("archived", 1)
