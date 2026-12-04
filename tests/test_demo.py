"""The demo: applai demo record runs the agents once on the demo offers, the demo replays them."""

import json
import shutil
from collections import Counter
from pathlib import Path
from typing import Any

import denylist
import pii
import pytest
from conftest import build_once  # type: ignore[import-not-found]
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai import demo, demo_fill
from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    FailureKind,
    ReplayBackend,
    Usage,
    read_recordings,
    recording_key,
)
from applai.bench.triage import DEMO_DIR
from applai.cli import main
from applai.database import open_database
from applai.models import AgentRun, Application
from applai.sent import sent_answers, sent_slots
from applai.trace import OK
from applai.triage import TAGS


def _sentence(company: str) -> dict[str, Any]:
    text = f"Pour {company}, j'ai réduit le traitement nocturne de Ventolune Énergie à 40 minutes."
    return {"text": text, "facts": ["F2"]}


def _card(sent: dict[str, Any]) -> dict[str, Any]:
    score = 80 if "engineer" in sent["offer"]["title"] else 15
    return {"score": score, "tags": {tag: {"text": "Non précisé.", "verdict": "?"} for tag in TAGS},
            "about": "Une entreprise lyonnaise.", "mission": ["Construire", "Maintenir"],
            "pros": [], "cons": [], "fixed_term_months": None, "work_mode": None,
            "years_required": None, "contract": None}  # fmt: skip


def _draft(sent: dict[str, Any]) -> dict[str, Any]:
    sentence = _sentence(sent["offer"]["company"])  # so each application's judge input differs
    output: dict[str, Any] = {"answers": {str(q["field"]): [sentence] for q in sent["questions"]}}
    if "cover_letter" in sent:
        output["cover_letter"] = [[sentence], [sentence], [sentence]]
    return output


def _judge(sent: dict[str, Any]) -> dict[str, Any]:
    return {"verdicts": [{"supported": True, "reason": None} for _ in sent["sentences"]]}


def _tailor(_: dict[str, Any]) -> dict[str, Any]:
    return {"headline": "Data engineer", "photo": "without", "photo_reason": "Aucune photo.",
            "intro": None, "intro_facts": [], "changes": []}  # fmt: skip


def _review(_: dict[str, Any]) -> dict[str, Any]:
    problem = {"severity": "warning", "field": "Téléphone", "message": "À vérifier."}
    return {"problems": [problem]}


OUTPUTS = {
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


@pytest.fixture(scope="session")
def recorded_fills_snapshot(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Real Playwright fills for Models(), recorded once across all xdist workers."""

    def _build(staging: Path) -> None:
        saved_rec, saved_fills = demo.RECORDINGS, demo_fill.FILLS
        demo.RECORDINGS = staging / "recordings.json"
        demo_fill.FILLS = staging / "fills"
        try:
            main(["demo", "record"], runner=AgentRunner(Models()))
        finally:
            demo.RECORDINGS, demo_fill.FILLS = saved_rec, saved_fills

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


@pytest.fixture
def empty_recordings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Empty recordings.json and empty fills/ for tests that exercise Playwright record_fills."""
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


def test_record_fills_each_checked_demo_form_with_playwright_once(empty_recordings: Path):
    models = Models()

    main(["demo", "record"], runner=AgentRunner(models))

    fills = empty_recordings.parent / "fills"
    states = {path.stem: json.loads(path.read_text()) for path in fills.glob("*.json")}
    drafted = Counter(spec.name for spec in models.specs)["drafting"]
    # All but the dropped one; the two forms that ask only a letter share their plan.
    assert len(states) == drafted - 2
    assert sorted(path.stem for path in fills.glob("*.png")) == sorted(states)
    assert all((fills / f"{key}.png").read_bytes().startswith(b"\x89PNG") for key in states)
    for fields in states.values():
        assert not [field for field in fields if field.get("unfilled")]
        assert {"Jeanne", "Dupont", "jeanne.dupont@example.org"} <= {f.get("value") for f in fields}
    letters = [f["file"] for fields in states.values() for f in fields if f.get("file")]
    assert letters and set(letters) == {"Lettre_de_motivation_Jeanne_Dupont.pdf"}
    assert pii.main([str(path) for path in fills.glob("*.json")]) == 0
    written = {path: path.stat().st_mtime_ns for path in fills.iterdir()}

    main(["demo", "record"], runner=AgentRunner(Models()))

    assert {path: path.stat().st_mtime_ns for path in fills.iterdir()} == written


def test_a_form_not_filled_whole_is_printed_not_recorded_and_the_next_record_fills_it(
    empty_recordings: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    form_html = demo_fill.form_html

    def changed(fields: list[dict[str, Any]]) -> str:  # each label changed since the plan
        return form_html([{**field, "label": f"{field['label']} (modifié)"} for field in fields])

    monkeypatch.setattr(demo_fill, "form_html", changed)

    main(["demo", "record"], runner=AgentRunner(Models()))

    assert "fields not filled" in capsys.readouterr().out
    fills = empty_recordings.parent / "fills"
    assert not fills.exists() or list(fills.iterdir()) == []
    monkeypatch.setattr(demo_fill, "form_html", form_html)

    main(["demo", "record"], runner=AgentRunner(Models()))

    assert len(list(fills.glob("*.json"))) == len(list(fills.glob("*.png"))) > 0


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
