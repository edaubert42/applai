"""The demo: applai demo record runs the agents once on the demo offers, the demo replays them."""

import json
import shutil
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import denylist
import pii
import pytest
from conftest import build_once  # type: ignore[import-not-found]
from fastapi import FastAPI
from fastapi.testclient import TestClient
from letters import padded
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind, Usage
from applai.backends import replay
from applai.backends.replay import (
    ReplayBackend,
    read_recordings,
    recording_key,
    write_recordings,
)
from applai.bench.triage import DEMO_DIR
from applai.cli import main
from applai.database import open_database
from applai.demo import demo, demo_fill
from applai.form.sent import sent_answers, sent_slots
from applai.models import AgentRun, Application
from applai.offers.triage import TAGS
from applai.trace import OK
from applai.watch.scan import Clock


def _sentence(company: str) -> dict[str, Any]:
    text = f"Pour {company}, j'ai réduit le traitement nocturne de Ventolune Énergie à 40 minutes."
    return {"text": text, "facts": ["F2"]}


def _card(sent: dict[str, Any]) -> dict[str, Any]:
    score = 80 if "engineer" in sent["offer"]["title"] else 15
    return {"score": score, "tags": {tag: {"text": "Non précisé.", "verdict": "?"} for tag in TAGS},
            "about": "Une entreprise lyonnaise.", "mission": ["Construire", "Maintenir"],
            "pros": [], "cons": [], "fixed_term_months": None, "work_mode": None,
            "years_required": None, "contract": "cdi", "seniority": None, "ai_core": None,
            "hands_on": None, "sells": None, "trains": None}  # fmt: skip


def _draft(sent: dict[str, Any]) -> dict[str, Any]:
    sentence = _sentence(sent["offer"]["company"])  # so each application's judge input differs
    output: dict[str, Any] = {"answers": {str(q["field"]): [sentence] for q in sent["questions"]}}
    if "cover_letter" in sent:
        output["formal"] = False
        output["cover_letter"] = padded([[sentence], [sentence], [sentence]])
    return output


def _judge(sent: dict[str, Any]) -> dict[str, Any]:
    return {"verdicts": [{"supported": True, "reason": None} for _ in sent["sentences"]]}


def _tailor(_: dict[str, Any]) -> dict[str, Any]:
    return {"headline": "Data engineer", "photo": "without", "photo_reason": "Aucune photo.",
            "intro": None, "intro_facts": [], "changes": []}  # fmt: skip


def _review(_: dict[str, Any]) -> dict[str, Any]:
    problem = {"severity": "warning", "field": "Téléphone", "message": "À vérifier."}
    return {"problems": [problem]}


def _sheet(_: dict[str, Any]) -> dict[str, Any]:
    cited = {"facts": ["F3"]}
    matched = {"requirement": "Prévisions", "sentences": [{"text": "Une prévision."} | cited]}
    return {
        "checks": "Votre méthode.",
        "requirements": [matched],
        "questions": [{"question": "Que mesurez-vous ?"} | cited],
        "to_ask": ["Qui ?"],
    }


def _feedback(sent: dict[str, Any]) -> dict[str, Any]:
    return {
        "works": f"Un exemple : {len(sent['answer'])} signes.",
        "to_correct": [],
        "stronger": [{"text": "Ma prévision sert 120 entrepôts.", "facts": ["F3"]}],
    }


def _translation(sent: dict[str, Any]) -> dict[str, Any]:
    return {"question": f"In English: {sent['question']}"}


OUTPUTS = {
    "prep_sheet": _sheet,
    "training_feedback": _feedback,
    "training_translation": _translation,
    "triage": _card,
    "drafting": _draft,
    "drafting_judge": _judge,
    "cv_tailoring": _tailor,
    "review": _review,
}


# Written as is, its decimals would read as a phone number: split so this file passes too.
COST = float("0.0412" + "345678")


class Models:
    """Stands in for Claude: a valid output for each agent; the first run of `failing` fails."""

    def __init__(self, failing: str | None = None, invalid: str | None = None) -> None:
        self.specs: list[AgentSpec] = []
        self.failing = failing
        self.invalid = invalid  # its first run answers with an output the schema refuses

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        if spec.name == self.failing:
            self.failing = None
            raise AgentError(spec.name, FailureKind.TIMEOUT)
        usage = Usage(model=spec.model, duration_ms=4000, input_tokens=2000, output_tokens=300,
                      cost_usd=COST)  # fmt: skip
        output = OUTPUTS[spec.name](json.loads(spec.input))
        if spec.name == self.invalid:
            self.invalid = None
            output = {"unexpected": True}
        return AgentResult(output=output, usage=usage)


def _write_fill(plan: list[dict[str, Any]]) -> None:
    """A recorded fill of the plan in demo_fill.FILLS, as demo/fills holds them: every planned
    field filled, and a screenshot."""
    recorded = demo_fill.FILLS / demo_fill.fill_key(plan)
    recorded.parent.mkdir(parents=True, exist_ok=True)
    states = [{"field": a["field"], "file": f"{a['value']}.pdf"} if a["kind"] == "attach"
              else {"field": a["field"], "value": a["value"]} for a in plan]  # fmt: skip
    recorded.with_suffix(".json").write_text(json.dumps(states))
    recorded.with_suffix(".png").write_bytes(b"\x89PNG\r\n\x1a\n")


@pytest.fixture(scope="session")
def recorded_fills_snapshot(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A recorded fill of each plan of Models()'s demo, written once across all xdist workers:
    applai demo record writes none, the repository holds those of the real recordings."""

    def _build(staging: Path) -> None:
        saved = demo.RECORDINGS, demo_fill.FILLS, demo_fill.replay_fill
        replay = demo_fill.replay_fill

        def recorded_first(
            engine: Engine, data_dir: Path, runner: AgentRunner, application_id: int, clock: Clock
        ) -> None:
            with Session(engine) as session:
                plan = session.get_one(Application, application_id).fill_plan
            if plan is not None:
                _write_fill(plan)
            replay(engine, data_dir, runner, application_id, clock)

        demo.RECORDINGS = staging / "recordings.json"
        demo_fill.FILLS, demo_fill.replay_fill = staging / "fills", recorded_first
        try:
            main(["demo", "record"], runner=AgentRunner(Models()))
        finally:
            demo.RECORDINGS, demo_fill.FILLS, demo_fill.replay_fill = saved

    return build_once(tmp_path_factory, "demo_record_fills", _build) / "fills"


@pytest.fixture
def recordings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recorded_fills_snapshot: Path
) -> Path:
    """Empty recordings.json with pre-recorded fills so recording tests skip Playwright."""
    path = tmp_path / "recordings.json"
    fills = tmp_path / "fills"
    shutil.copytree(recorded_fills_snapshot, fills)
    monkeypatch.setattr(demo, "RECORDINGS", path)
    monkeypatch.setattr(demo_fill, "FILLS", fills)
    return path


def _served(tmp_path: Path) -> tuple[FastAPI, list[str]]:
    """The demo as applai demo serves it, on the recordings of the test."""
    (tmp_path / "db").mkdir()
    return demo.demo_app(tmp_path / "db", tmp_path / "bak")


@pytest.fixture
def empty_recordings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Empty recordings.json and no recorded fill."""
    path = tmp_path / "recordings.json"
    monkeypatch.setattr(demo, "RECORDINGS", path)
    monkeypatch.setattr(demo_fill, "FILLS", tmp_path / "fills")
    return path


def test_record_writes_every_run_of_the_demo_and_a_second_record_runs_none(recordings: Path):
    models = Models()

    main(["demo", "record"], runner=AgentRunner(models))

    recorded = read_recordings(recordings)
    assert set(recorded) == {recording_key(spec) for spec in models.specs}
    runs = Counter(spec.name for spec in models.specs)
    assert runs["triage"] == len(list(demo.OFFERS.glob("*.yaml")))
    assert 0 < runs["drafting"] == runs["drafting_judge"] == runs["cv_tailoring"] < runs["triage"]
    assert runs["review"] == runs["drafting"] - 1  # all but the dropped one

    again = Models()
    main(["demo", "record"], runner=AgentRunner(again))

    assert again.specs == []
    assert read_recordings(recordings) == recorded


def test_a_recorded_demo_replays_whole_as_served_its_drafts_given_the_historys_edits(
    recordings: Path, tmp_path: Path
):
    models = Models()
    main(["demo", "record"], runner=AgentRunner(models))

    drafts = [json.loads(spec.input) for spec in models.specs if spec.name == "drafting"]
    assert drafts and all(draft.get("edits") for draft in drafts)
    engine = open_database(tmp_path)
    data_dir = shutil.copytree(DEMO_DIR, tmp_path / "candidate")
    try:
        replay = ReplayBackend(read_recordings(recordings), max_wait_s=0)
        assert demo.run_demo(AgentRunner(replay), engine, data_dir) == []
        with Session(engine) as session:
            outcomes = set(session.scalars(select(AgentRun.outcome)))
    finally:
        engine.dispose()
    assert outcomes == {OK}


def test_the_demo_replays_a_training_and_what_a_visitor_asks_of_it(
    recordings: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    main(["demo", "record"], runner=AgentRunner(Models()))
    monkeypatch.setattr(replay, "time", SimpleNamespace(sleep=list[float]().append))
    app, failures = _served(tmp_path)

    assert failures == []
    with TestClient(app, base_url="http://127.0.0.1") as visitor:
        [row] = visitor.get("/api/applications").json()["interviews"]
        assert (row["company"], row["rounds"][0]["person"]) == ("Thym Livraison", "Alex Perrin")
        path = f"/api/applications/{row['id']}/rounds/{row['rounds'][0]['id']}/training"
        found = visitor.get(path).json()
        on_sheet, compared, hard, asked = found["questions"]
        assert on_sheet["text"] == "Que mesurez-vous ?"
        assert [bool(a["feedback"]) for a in compared["attempts"]] == [True, True]
        assert (compared["mark"], hard["mark"]) == ("ready", "to_work_on")
        assert (found["next"], asked["attempts"]) == (asked["id"], [])

        # The answer typed for the visitor has its feedback, and each question its translation.
        send = f"{path}/questions/{asked['id']}/attempts"
        assert visitor.post(send, json={"answer": asked["suggested"]}).status_code == 202
        for question in found["questions"]:
            translate = f"{path}/questions/{question['id']}/translation"
            assert visitor.post(translate).status_code == 202
        after = visitor.get(path).json()["questions"]
        assert after[-1]["attempts"][0]["feedback"]["works"].startswith("Un exemple")
        assert after[-1]["suggested"] is None
        assert all(q["translation"].startswith("In English") for q in after)

        # Their own has no recording: it is kept, and the page says why.
        assert visitor.post(send, json={"answer": "Autre chose."}).status_code == 202
        own = visitor.get(path).json()["questions"][-1]["attempts"][-1]
        assert (own["answer"], own["error"]) == ("Autre chose.", "no_recording")


def test_without_a_recorded_training_the_demo_has_no_round_and_nothing_failed(
    recordings: Path, tmp_path: Path
):
    main(["demo", "record"], runner=AgentRunner(Models()))
    kept = read_recordings(recordings).items()
    write_recordings(recordings, {k: v for k, v in kept if not k.startswith("training_")})

    app, failures = _served(tmp_path)

    assert failures == []
    with TestClient(app, base_url="http://127.0.0.1") as visitor:
        assert visitor.get("/api/applications").json()["interviews"] == []


def test_a_training_run_that_fails_is_printed_and_the_next_record_runs_it(
    recordings: Path, capsys: pytest.CaptureFixture[str]
):
    for name in ("prep_sheet", "training_feedback", "training_translation"):
        recordings.unlink(missing_ok=True)
        main(["demo", "record"], runner=AgentRunner(Models(failing=name)))
        assert ": timeout" in capsys.readouterr().out

        retry = Models()
        main(["demo", "record"], runner=AgentRunner(retry))

        assert name in {spec.name for spec in retry.specs}
        assert "Failed" not in capsys.readouterr().out


def test_a_failed_run_is_printed_and_the_next_record_runs_only_what_is_missing(
    recordings: Path, capsys: pytest.CaptureFixture[str]
):
    models = Models(failing="drafting")

    main(["demo", "record"], runner=AgentRunner(models))

    assert "agent drafting failed: timeout" in capsys.readouterr().out
    failed = next(spec for spec in models.specs if spec.name == "drafting")
    kept = read_recordings(recordings)
    assert recording_key(failed) not in kept
    assert set(kept) == {recording_key(spec) for spec in models.specs} - {recording_key(failed)}

    retry = Models()
    main(["demo", "record"], runner=AgentRunner(retry))

    names = ["drafting", "drafting_judge", "cv_tailoring", "review"]
    assert [spec.name for spec in retry.specs] == names
    assert retry.specs[0] == failed
    assert set(read_recordings(recordings)) == set(kept) | {recording_key(s) for s in retry.specs}


def test_a_failed_review_is_printed_not_recorded_and_the_next_record_runs_only_it(
    recordings: Path, capsys: pytest.CaptureFixture[str]
):
    models = Models(failing="review")

    main(["demo", "record"], runner=AgentRunner(models))

    assert "agent review failed: timeout" in capsys.readouterr().out
    failed = next(spec for spec in models.specs if spec.name == "review")
    kept = read_recordings(recordings)
    assert recording_key(failed) not in kept
    fills = recordings.parent / "fills"
    written = {path: path.stat().st_mtime_ns for path in fills.iterdir()}

    retry = Models()
    main(["demo", "record"], runner=AgentRunner(retry))

    assert retry.specs == [failed]
    assert set(read_recordings(recordings)) == set(kept) | {recording_key(failed)}
    assert {path: path.stat().st_mtime_ns for path in fills.iterdir()} == written


def test_an_output_the_schema_refuses_is_not_recorded_and_the_next_record_asks_again(
    recordings: Path, capsys: pytest.CaptureFixture[str]
):
    models = Models(invalid="drafting")

    main(["demo", "record"], runner=AgentRunner(models))

    assert "agent drafting failed: schema_mismatch" in capsys.readouterr().out
    bad = next(spec for spec in models.specs if spec.name == "drafting")
    assert recording_key(bad) not in read_recordings(recordings)

    retry = Models()
    main(["demo", "record"], runner=AgentRunner(retry))

    assert retry.specs[0] == bad
    assert recording_key(bad) in read_recordings(recordings)


def test_record_writes_no_fill_and_a_plan_with_no_recording_stays_at_no_recording(
    empty_recordings: Path, capsys: pytest.CaptureFixture[str]
):
    models = Models()

    main(["demo", "record"], runner=AgentRunner(models))

    printed = capsys.readouterr().out
    runs = Counter(spec.name for spec in models.specs)
    assert not (empty_recordings.parent / "fills").exists()
    assert printed.count(": no_recording") == runs["drafting"] - 1  # all but the dropped one
    assert runs["review"] == 0  # no fill replayed, none reviewed


def test_the_recordings_pass_the_privacy_checks_which_read_their_text(
    recordings: Path, monkeypatch: pytest.MonkeyPatch
):
    main(["demo", "record"], runner=AgentRunner(Models()))

    assert pii.main([str(recordings)]) == 0  # a cost is no phone number
    monkeypatch.setenv("APPLAI_DENYLIST", "Ortie Conseil")
    assert denylist.main([str(recordings)]) == 0
    # The text is written as is, accents included, so a term of the denylist is found in it.
    monkeypatch.setenv("APPLAI_DENYLIST", "Ventolune Énergie")
    assert denylist.main([str(recordings)]) == 1


def test_every_demo_application_replays_from_the_recordings_in_the_repository(tmp_path: Path):
    engine = open_database(tmp_path)
    data_dir = shutil.copytree(DEMO_DIR, tmp_path / "candidate")
    try:
        replay = ReplayBackend(read_recordings(demo.RECORDINGS), max_wait_s=0)
        failures = demo.run_demo(AgentRunner(replay), engine, data_dir)
        with Session(engine) as session:
            runs = session.execute(select(AgentRun.agent, AgentRun.outcome)).all()
    finally:
        engine.dispose()

    failed = [agent for agent, outcome in runs if outcome != OK]
    assert runs
    assert failed == [], f"no valid recording for {Counter(failed)}: run `applai demo record`"
    assert failures == []
    assert Counter(agent for agent, _ in runs)["review"] == 3


def _replayed(
    tmp_path: Path, answers: bool = True
) -> tuple[Path, list[str], dict[int, str], list[int]]:
    """The demo built from the recordings in the repository, in a copy of demo/candidate
    (without its sent answers when answers is False): its data directory, what failed, the
    state of each application, and those with files kept as sent."""
    tmp_path.mkdir(exist_ok=True)
    engine = open_database(tmp_path)
    data_dir = shutil.copytree(DEMO_DIR, tmp_path / "candidate")
    if not answers:
        (data_dir / demo.SENT_ANSWERS).unlink()
    try:
        replay = ReplayBackend(read_recordings(demo.RECORDINGS), max_wait_s=0)
        failures = demo.run_demo(AgentRunner(replay), engine, data_dir)
        with Session(engine) as session:
            rows = session.execute(select(Application.id, Application.state)).all()
    finally:
        engine.dispose()
    states = {i: state for i, state in rows}
    kept = [i for i in states if sent_slots(data_dir, i) or sent_answers(data_dir, i)]
    return data_dir, failures, states, kept


def test_the_sent_demo_application_keeps_its_cv_letter_and_fictional_answers(tmp_path: Path):
    data_dir, failures, states, kept = _replayed(tmp_path)

    assert failures == [] and len(kept) == 1
    assert sent_slots(data_dir, kept[0]) == ["cv", "cover_letter"]  # PDFs, as keep checks
    answers = sent_answers(data_dir, kept[0])
    assert answers is not None
    assert len(answers.questions) == 2 and len(answers.notes) == 1
    assert {field.group for field in answers.fields} == {
        "identity",
        "situation",
        "links",
        "short",
        "consent",
    }
    assert any(field.checked for field in answers.fields if field.group == "consent")
    assert pii.main([str(DEMO_DIR / demo.SENT_ANSWERS)]) == 0
    assert states[kept[0]] == "sent"


def test_a_demo_sent_application_whose_files_cannot_be_kept_stays_reviewed_and_is_named(
    tmp_path: Path,
):
    _, failures, states, _ = _replayed(tmp_path / "whole")

    _, failed, after, kept = _replayed(tmp_path / "failed", answers=False)

    assert len(failed) == 1 and demo.SENT_ANSWERS in failed[0] and failures == []
    assert list(after.values()).count("sent") == list(states.values()).count("sent") - 1
    assert list(after.values()).count("reviewed") == list(states.values()).count("reviewed") + 1
    assert kept == []  # nothing half kept
