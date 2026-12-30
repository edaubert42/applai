"""The debrief of an interview round (#1510): what the candidate notes after it, the next round it
adds or fills, the questions it marks to work on, and what the next prep sheet is told of it. Real
SQLite, app and files; the model is faked."""

import json
import threading
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fake_microsoft import FakeMicrosoft
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from helpers import client_with
from reply_mails import (
    REFUSAL,
    agent_answer,
    board_row,
    changes_after_send,
    model_asked,
    read_the_replies,
    reply_mail,
    sent_application,
)
from reply_mails import described_application as _application
from reply_mails import rounds_of as _rounds
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentResult, FakeBackend, Usage
from applai.app import create_app
from applai.models import InterviewRound

NIGHT, FORECAST = (
    "Que faites-vous quand un pipeline casse la nuit ?",
    "Votre prévision est fiable ?",
)
SHEET: dict[str, Any] = {
    "checks": "…",
    "requirements": [
        {"requirement": "Prévision", "sentences": [{"text": "Oui.", "facts": ["F3"]}]}
    ],
    "questions": [{"question": FORECAST, "facts": ["F3"]}],
    "to_ask": ["Qui ?"],
}
AT = "2027-01-21T13:00:00Z"


def _sheet(sheet: dict[str, Any] = SHEET) -> AgentResult:
    return AgentResult(output=sheet, usage=Usage(model="claude-opus-5-6", cost_usd=0.2))


@pytest.fixture
def data_dir(profiled_dir: Path) -> Path:
    return profiled_dir


@pytest.fixture
def app_id(engine: Engine) -> int:
    return _application(engine)


@pytest.fixture
def client(data_dir: Path, app_id: int) -> Generator[TestClient]:
    with client_with(data_dir) as client:
        yield client


def _url(app_id: int, round_id: int | None = None, end: str = "") -> str:
    return f"/api/applications/{app_id}/rounds" + (f"/{round_id}{end}" if round_id else "")


def _add(client: TestClient, app_id: int, **values: Any) -> int:
    empty = {"starts_at": None, "ends_at": None, "person": None, "link": None}
    body = {"kind": "technical", "status": "planned", **empty, **values}
    assert client.post(_url(app_id), json=body).status_code == 204
    return _rounds(client, app_id)[-1]["id"]


def _patch(client: TestClient, app_id: int, id: int, **changes: Any) -> int:
    return client.patch(_url(app_id, id), json=changes).status_code


def _written(version: int = 0, hard: tuple[str, ...] = (), **parts: Any) -> dict[str, Any]:
    questions = [{"text": text, "hard": text in hard} for text in (FORECAST, NIGHT)]
    empty = {"questions": questions, "went_well": "", "was_hard": "", "next": None}
    return {"version": version, **empty, **parts}


def _save(client: TestClient, app_id: int, id: int, body: dict[str, Any]) -> tuple[int, Any]:
    """The status of the answer, and the version saved or why it is refused."""
    answer = client.put(_url(app_id, id, "/debrief"), json=body)
    said = answer.json()
    return answer.status_code, said["version"] if answer.is_success else said["detail"]


def _another(pick: int | str | None = None, **values: Any) -> dict[str, Any]:
    return {"step": "round", "pick": pick, **values}


def _waiting(day: str | None) -> dict[str, Any]:
    return {"step": "waiting", "answer_on": day}


def _training(client: TestClient, app_id: int, id: int) -> list[dict[str, Any]]:
    return client.get(_url(app_id, id, "/training")).json()["questions"]


def _marks(client: TestClient, app_id: int, id: int) -> dict[str, str | None]:
    return {question["text"]: question["mark"] for question in _training(client, app_id, id)}


def test_every_part_is_optional_and_a_debrief_can_be_changed_later(client: TestClient, app_id: int):
    id = _add(client, app_id, status="done")
    assert _rounds(client, app_id)[0]["debrief"] is None

    empty = _written(questions=[])
    assert _save(client, app_id, id, empty) == (200, 1)
    assert _rounds(client, app_id)[0]["debrief"] == empty | {"version": 1, "next_round": None}

    full = _written(1, went_well=" L'exemple des 6 heures. ", was_hard="La panne de nuit.")
    assert _save(client, app_id, id, full) == (200, 2)
    [round] = _rounds(client, app_id)
    assert (round["status"], round["debrief"]) == (
        "done",
        full | {"version": 2, "went_well": "L'exemple des 6 heures.", "next_round": None},
    )


@pytest.mark.parametrize("sent", ["alone", "beside others"])
def test_a_next_step_adds_the_next_round_and_its_sheet_starts_from_the_debrief(
    engine: Engine, data_dir: Path, app_id: int, sent: str
):
    backend = FakeBackend([_sheet()] * 3)
    with client_with(data_dir, backend) as client:
        if sent == "beside others":
            _add(client, app_id, kind="final")
        id = _add(client, app_id, kind="first_call", status="done")
        # None planned: one is added. One is, and the candidate says it is not the next one.
        pick = None if sent == "alone" else "new"
        body = _written(
            hard=(NIGHT,),
            went_well="L'exemple.",
            was_hard="Réponse trop longue.",
            next=_another(pick, kind="exercise", starts_at=AT),
        )
        before = len(backend.specs)

        assert _save(client, app_id, id, body) == (200, 1)

        added = _rounds(client, app_id)[-1]
        assert (added["kind"], added["starts_at"], added["status"]) == ("exercise", AT, "planned")
        assert added["prep_sheet"]["kind"] == "exercise"
        assert len(backend.specs) == before + 1
        told = json.loads(backend.specs[-1].input)["earlier_debriefs"]
        assert told == [
            {
                "kind": "first_call",
                "questions_asked": [FORECAST, NIGHT],
                "questions_hard": [NIGHT],
                "went_well": "L'exemple.",
                "was_hard": "Réponse trop longue.",
            }
        ]
        prompt = " ".join(backend.specs[-1].system_prompt.split())
        assert "earlier_debriefs" in prompt and "They are not facts" in prompt


def test_only_the_debriefs_of_the_earlier_rounds_held_of_the_same_application_are_told(
    engine: Engine, data_dir: Path, app_id: int
):
    backend = FakeBackend([_sheet()] * 6)
    with client_with(data_dir, backend) as client:
        other = _application(engine, "Pivoine Analytics")
        for application, status, said in [
            (other, "done", "autre société"),
            (app_id, "done", "faite"),
            (app_id, "done", ""),  # an empty one says nothing
            (app_id, "cancelled", "annulée"),
        ]:
            id = _add(client, application, status=status)
            body = _written(questions=[], was_hard=said)
            assert _save(client, application, id, body)[0] == 200
        next_one = _add(client, app_id)
        later = _add(client, app_id, status="done")
        assert _save(client, app_id, later, _written(was_hard="plus tard"))[0] == 200

        assert client.post(_url(app_id, next_one, "/prep-sheet")).status_code == 202

        told = [json.loads(spec.input).get("earlier_debriefs") for spec in backend.specs]
        assert told == [[{"kind": "technical", "was_hard": "faite"}]] * 2

        # Back to planned, the round did not take place: its debrief stays, told to no sheet.
        held = _rounds(client, app_id)[0]["id"]
        assert _patch(client, app_id, held, status="planned") == 204
        assert _rounds(client, app_id)[0]["debrief"]["was_hard"] == "faite"
        assert client.post(_url(app_id, next_one, "/prep-sheet")).status_code == 202
        assert "earlier_debriefs" not in json.loads(backend.specs[-1].input)


def test_a_sheet_that_cites_a_debrief_is_refused(data_dir: Path, app_id: int):
    cited = {"text": "J'ai convaincu l'équipe.", "facts": ["earlier_debriefs"]}
    wrong = SHEET | {"requirements": [{"requirement": "Prévision", "sentences": [cited]}]}
    with client_with(data_dir, FakeBackend([_sheet(wrong)])) as client:
        id = _add(client, app_id, status="done")
        body = _written(went_well="J'ai convaincu l'équipe.", next=_another(kind="team"))

        assert _save(client, app_id, id, body) == (200, 1)

        added = _rounds(client, app_id)[-1]
        assert added["prep_sheet"] is None
        assert added["prep_error"].startswith("schema_mismatch")


def test_a_next_step_fills_the_round_picked_with_what_was_typed_alone(
    client: TestClient, app_id: int
):
    id = _add(client, app_id, status="done")
    twins = [_add(client, app_id, person="Alix Exemple", starts_at=AT) for _ in range(2)]
    before = _rounds(client, app_id)

    # Several could be the one: the candidate picks, and nothing is saved until they do.
    body = _written(next=_another(kind="final"))
    assert _save(client, app_id, id, body) == (409, "debrief_pick")
    assert _rounds(client, app_id) == before

    body = _written(next=_another(twins[1], kind="final"))
    assert _save(client, app_id, id, body) == (200, 1)

    done, first, second = _rounds(client, app_id)
    assert (first, second) == (before[1], before[2] | {"kind": "final"})
    assert done["debrief"]["next_round"] == twins[1]


@pytest.mark.parametrize("why", ["itself", "done meanwhile", "deleted", "another application's"])
def test_a_round_that_cannot_be_the_next_one_is_refused_and_nothing_is_saved(
    engine: Engine, client: TestClient, app_id: int, why: str
):
    id = _add(client, app_id, status="planned" if why == "itself" else "done")
    if why == "another application's":
        pick = _add(client, _application(engine, "Pivoine Analytics"))
    else:
        pick = id if why == "itself" else _add(client, app_id)
    if why == "done meanwhile":
        assert _patch(client, app_id, pick, status="done") == 204
    elif why == "deleted":
        assert client.delete(_url(app_id, pick)).status_code == 204
    before = _rounds(client, app_id)

    body = _written(hard=(NIGHT,), next=_another(pick, kind="final"))
    assert _save(client, app_id, id, body) == (409, "debrief_pick")

    assert _rounds(client, app_id) == before
    assert _marks(client, app_id, id) == {}


def test_a_round_a_mail_added_meanwhile_is_not_added_twice(client: TestClient, app_id: int):
    id = _add(client, app_id, status="done")
    _add(client, app_id, starts_at=AT)  # the page of the debrief does not show it yet

    body = _written(next=_another(kind="team", starts_at=AT))

    assert _save(client, app_id, id, body) == (409, "debrief_pick")
    assert len(_rounds(client, app_id)) == 2


def test_a_date_that_makes_the_next_round_invalid_saves_nothing(client: TestClient, app_id: int):
    id = _add(client, app_id, status="done")
    planned = _add(client, app_id, ends_at="2027-01-20T10:00:00Z")
    before = _rounds(client, app_id)

    body = _written(hard=(NIGHT,), next=_another(planned, starts_at=AT))  # after its end
    assert client.put(_url(app_id, id, "/debrief"), json=body).status_code == 422
    body = _written(next=_another("new", kind="team", starts_at="0001-01-01T00:00:00+01:00"))
    assert client.put(_url(app_id, id, "/debrief"), json=body).status_code == 422

    assert _rounds(client, app_id) == before
    assert _marks(client, app_id, id) == {}


@pytest.mark.parametrize("edited", [False, True], ids=["the same", "edited since"])
def test_a_debrief_sent_again_after_a_lost_answer_adds_no_second_round(
    client: TestClient, app_id: int, edited: bool
):
    id = _add(client, app_id, status="done")
    body = _written(hard=(NIGHT,), next=_another(kind="team", starts_at=AT))
    assert _save(client, app_id, id, body) == (200, 1)
    saved = _rounds(client, app_id)

    if edited:  # the page still holds the version before its own save
        body |= {"went_well": "L'exemple."}
        assert _save(client, app_id, id, body) == (409, "debrief_changed")
        assert _rounds(client, app_id) == saved
        body |= {"version": 1}
        assert _save(client, app_id, id, body) == (200, 2)
    else:
        assert _save(client, app_id, id, body) == (200, 1)
        assert _rounds(client, app_id) == saved

    assert len(_rounds(client, app_id)) == 2
    assert [q["text"] for q in _training(client, app_id, id)] == [NIGHT]


def test_a_debrief_whose_next_round_was_deleted_adds_it_again_when_asked(
    client: TestClient, app_id: int
):
    id = _add(client, app_id, status="done")
    assert _save(client, app_id, id, _written(next=_another(kind="team"))) == (200, 1)
    assert client.delete(_url(app_id, _rounds(client, app_id)[1]["id"])).status_code == 204

    assert _save(client, app_id, id, _written(1, next=_another(kind="team"))) == (200, 2)

    assert [round["kind"] for round in _rounds(client, app_id)] == ["technical", "team"]


def test_two_overlapping_saves_never_lose_one_without_saying_so(client: TestClient, app_id: int):
    id = _add(client, app_id, status="done")
    bodies = [_written(was_hard=said, next=_another(kind="team")) for said in ("Un.", "Deux.")]
    both = threading.Barrier(2)

    def save(body: dict[str, Any]) -> tuple[int, Any]:
        both.wait(10)
        return _save(client, app_id, id, body)

    with ThreadPoolExecutor() as pool:
        answers = list(pool.map(save, bodies))

    assert sorted(answers) == [(200, 1), (409, "debrief_changed")]
    kept, added = _rounds(client, app_id)
    assert kept["debrief"]["was_hard"] == bodies[answers.index((200, 1))]["was_hard"]
    assert added["status"] == "planned"  # one, not two


def test_the_hard_questions_join_those_to_work_on_and_only_a_change_moves_a_mark(
    engine: Engine, data_dir: Path, app_id: int
):
    with client_with(data_dir, FakeBackend([_sheet()] * 2)) as client:
        id = _add(client, app_id)  # its sheet asks FORECAST
        assert _patch(client, app_id, id, status="done") == 204
        body = _written(hard=(FORECAST, NIGHT))
        assert _save(client, app_id, id, body) == (200, 1)

        # The sheet's question, in the same words, is the same one; the other is the candidate's.
        assert [(q["text"], q["origin"], q["mark"]) for q in _training(client, app_id, id)] == [
            (FORECAST, "sheet", "to_work_on"),
            (NIGHT, "added", "to_work_on"),
        ]
        other = _application(engine, "Pivoine Analytics")  # of any company
        assert set(_marks(client, other, _add(client, other))) == {FORECAST, NIGHT}

        # Ready since, in the training: a debrief saved again for its text leaves it so.
        ready = next(q["id"] for q in _training(client, app_id, id) if q["text"] == FORECAST)
        path = _url(app_id, id, f"/training/questions/{ready}/mark")
        assert client.put(path, json={"mark": "ready"}).status_code == 204
        body = _written(1, hard=(FORECAST, NIGHT), went_well="L'exemple.")
        assert _save(client, app_id, id, body) == (200, 2)
        assert _marks(client, app_id, id) == {FORECAST: "ready", NIGHT: "to_work_on"}

        # No longer hard: its mark goes, but not the one the candidate changed.
        assert _save(client, app_id, id, _written(2)) == (200, 3)
        assert _marks(client, app_id, id) == {FORECAST: "ready", NIGHT: None}


def test_a_question_already_to_work_on_from_another_round_is_asked_once(
    engine: Engine, client: TestClient, app_id: int
):
    ids = [_add(client, app_id, status="done") for _ in range(2)]
    for id in ids:
        assert _save(client, app_id, id, _written(hard=(NIGHT,))) == (200, 1)

    planned = _add(client, app_id)

    assert [question["text"] for question in _training(client, app_id, planned)] == [NIGHT]


@pytest.mark.parametrize("first", [0, 1], ids=["the older unmarks", "the latest unmarks"])
def test_a_question_keeps_its_mark_while_another_round_has_it_hard(
    client: TestClient, app_id: int, first: int
):
    ids = [_add(client, app_id, status="done") for _ in range(2)]
    for id in ids:
        assert _save(client, app_id, id, _written(hard=(NIGHT,))) == (200, 1)

    assert _save(client, app_id, ids[first], _written(1)) == (200, 2)
    assert _marks(client, app_id, ids[0])[NIGHT] == "to_work_on"

    assert _save(client, app_id, ids[1 - first], _written(1)) == (200, 2)
    assert _marks(client, app_id, ids[0])[NIGHT] is None


def test_a_round_filled_though_listed_earlier_is_told_of_the_debrief(data_dir: Path, app_id: int):
    backend = FakeBackend([_sheet()] * 4)
    with client_with(data_dir, backend) as client:
        planned = _add(client, app_id)
        id = _add(client, app_id, status="done")
        body = _written(questions=[], was_hard="La panne.", next=_another(planned))
        assert _save(client, app_id, id, body) == (200, 1)

        assert client.post(_url(app_id, planned, "/prep-sheet")).status_code == 202
        told = json.loads(backend.specs[-1].input)["earlier_debriefs"]
        assert told == [{"kind": "technical", "was_hard": "La panne."}]

        # No longer its next step, the round listed before it is told nothing.
        body |= {"version": 1, "next": _waiting(None)}
        assert _save(client, app_id, id, body) == (200, 2)
        assert client.post(_url(app_id, planned, "/prep-sheet")).status_code == 202
        assert "earlier_debriefs" not in json.loads(backend.specs[-1].input)


@pytest.mark.parametrize("refusal", ["by hand", "mail"])
def test_a_refused_application_takes_a_debrief_but_no_next_step(
    engine: Engine, data_dir: Path, app_id: int, microsoft: FakeMicrosoft, refusal: str
):
    url = f"/api/applications/{app_id}/refusal"
    with client_with(data_dir) as client:
        id = _add(client, app_id, status="done")
        assert _save(client, app_id, id, _written(next=_waiting("2027-01-12"))) == (200, 1)
        if refusal == "by hand":
            assert client.post(url).status_code == 204
        else:
            microsoft.mails.append(reply_mail(REFUSAL))
            backend = FakeBackend([agent_answer("refusal", [app_id])])
            assert read_the_replies(engine, data_dir, microsoft, backend) == []
        assert board_row(client, app_id)[0] == "refused"

        for step in (_another(kind="team"), _waiting(None)):  # chosen before the refusal was known
            body = _written(1, was_hard="La panne.", next=step)
            assert _save(client, app_id, id, body) == (409, "debrief_refused")
        body = _written(1, hard=(NIGHT,), was_hard="La panne.")
        assert _save(client, app_id, id, body) == (200, 2)
        assert _save(client, app_id, id, body) == (200, 2)  # its answer was lost

        [round] = _rounds(client, app_id)
        # The day the company gave stays, for the undo.
        assert round["debrief"]["next"] == _waiting("2027-01-12")
        assert round["debrief"]["was_hard"] == "La panne."
        assert _marks(client, app_id, id) == {NIGHT: "to_work_on"}
        assert client.delete(url).status_code == 204
        assert _rounds(client, app_id) == [round]


def test_a_refusal_after_a_debrief_keeps_it_with_the_rounds_and_is_recorded_once(
    engine: Engine, client: TestClient, app_id: int
):
    id = _add(client, app_id, status="done")
    _add(client, app_id)
    url = f"/api/applications/{app_id}/refusal"
    assert _save(client, app_id, id, _written(was_hard="La panne.")) == (200, 1)
    rounds = _rounds(client, app_id)

    assert client.post(url).status_code == 204
    # The retry of a save whose answers were lost.
    assert _save(client, app_id, id, _written(was_hard="La panne.")) == (200, 1)
    assert client.post(url).status_code == 409

    assert (board_row(client, app_id)[0], _rounds(client, app_id)) == ("refused", rounds)
    assert changes_after_send(engine, app_id) == [("sent", "refused", "candidate")]


class _Clock:
    now = datetime(2027, 1, 12, 9, 30, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


def test_the_row_says_the_day_given_for_the_answer_once_it_has_passed(data_dir: Path, app_id: int):
    clock = _Clock()
    app = create_app(data_dir, frontend_dir=data_dir / "none", clock=clock)
    with TestClient(app, base_url="http://127.0.0.1") as client:

        def late() -> str | None:
            return board_row(client, app_id)[1]["answer_late"]

        id = _add(client, app_id, status="done")
        assert late() is None
        assert _save(client, app_id, id, _written(next=_waiting("2027-01-12"))) == (200, 1)
        assert late() is None  # it is that day
        clock.now += timedelta(days=1)
        assert late() == str(date(2027, 1, 12))

        # A refusal ends the wait, its undo gives it back; so does a round planned, then deleted.
        refusal = f"/api/applications/{app_id}/refusal"
        assert client.post(refusal).status_code == 204
        assert late() is None
        assert client.delete(refusal).status_code == 204
        assert late() == "2027-01-12"
        planned = _add(client, app_id)
        assert late() is None
        # Once held, that round is the one the company answers about.
        assert _patch(client, app_id, planned, status="done") == 204
        assert late() is None
        assert client.delete(_url(app_id, planned)).status_code == 204
        assert late() == "2027-01-12"
        # Not held after all, and held again.
        assert _patch(client, app_id, id, status="planned") == 204
        assert late() is None
        assert _patch(client, app_id, id, status="done") == 204
        assert late() == "2027-01-12"
        # The company gave another day, then none.
        assert _save(client, app_id, id, _written(1, next=_waiting("2027-01-13"))) == (200, 2)
        assert late() is None
        clock.now += timedelta(days=7)
        assert _save(client, app_id, id, _written(2, next=_waiting(None))) == (200, 3)
        assert late() is None


def test_the_interview_undo_does_not_lose_the_debrief_of_a_round_only_a_mail_wrote(
    engine: Engine, client: TestClient, app_id: int
):
    id = _add(client, app_id, status="done")
    assert _save(client, app_id, id, _written(was_hard="La panne.")) == (200, 1)
    with Session(engine) as session, session.begin():  # as a mail would have made it
        session.get_one(InterviewRound, id).from_mail = ["kind"]
    assert _patch(client, app_id, id, status="planned") == 204

    assert client.delete(f"/api/applications/{app_id}/interview").status_code == 409

    assert _rounds(client, app_id)[0]["debrief"]["was_hard"] == "La panne."


def test_a_sheet_being_prepared_keeps_the_debrief_saved_meanwhile(data_dir: Path, app_id: int):
    hold = threading.Event()
    backend = FakeBackend([_sheet()], hold)
    with client_with(data_dir, backend) as client, ThreadPoolExecutor() as pool:
        body = {"kind": "team", "status": "planned", "starts_at": None, "ends_at": None}
        adding = pool.submit(client.post, _url(app_id), json=body | {"person": None, "link": None})
        try:
            model_asked(backend, 1)
            id = _rounds(client, app_id)[0]["id"]
            assert _save(client, app_id, id, _written(was_hard="La panne.")) == (200, 1)
        finally:
            hold.set()
        assert adding.result().status_code == 204

        [round] = _rounds(client, app_id)
        assert round["prep_sheet"] is not None
        assert round["debrief"]["was_hard"] == "La panne."


def test_an_unknown_round_an_unsent_application_and_a_wrong_value_are_refused(
    engine: Engine, client: TestClient, app_id: int
):
    id = _add(client, app_id, status="done")
    other = _application(engine, "Pivoine Analytics")
    for application, round_id in [(999, id), (app_id, 999), (other, id)]:
        assert _save(client, application, round_id, _written())[0] == 404
    validated = sent_application(engine, "Silo Nord", "Data Engineer", state="validated")
    assert _save(client, validated, id, _written())[0] == 409
    wrongs: list[dict[str, Any]] = [
        {"questions": [{"text": " ", "hard": True}]},
        {"questions": [{"text": "a" * 501, "hard": True}]},
        {"went_well": "a" * 5001},
        {"next": {"step": "refusal"}},  # the refusal has its own route
        {"next": _waiting("bientôt")},
        {"next": _another(kind="offer")},
    ]
    for wrong in wrongs:
        answer = client.put(_url(app_id, id, "/debrief"), json=_written(**wrong))
        assert answer.status_code == 422, wrong
    assert _rounds(client, app_id)[0]["debrief"] is None
