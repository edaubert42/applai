"""applai check: Review on the files sent outside applAI, before applai sent keeps them."""

import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from demo_profile import profile_without_cv_sources
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from text_pdf import text_pdf

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.cli import main
from applai.database import open_database
from applai.form.review_form import REVIEW_MODEL
from applai.models import AgentRun, Application, Offer

OFFER_URL = "https://jobs.example.org/pivoine/data-engineer-stage"
CV, TITLE = "CV_Jeanne_Dupont.pdf", "Data engineer · Stage 6 mois"
LETTER = ("Objet : Candidature au poste de Data engineer", "Je rejoins Pivoine Analytics.")
ANSWERS = {"questions": [{"label": "Pourquoi nous ?", "answer": "J'ai prévu 120 entrepôts."}],
           "notes": ["Salaire non demandé."]}  # fmt: skip


def review_ok(*problems: dict[str, str]) -> AgentResult:
    usage = Usage(model=REVIEW_MODEL, duration_ms=90, input_tokens=300, output_tokens=40)
    return AgentResult(output={"problems": list(problems)}, usage=usage)


@pytest.fixture
def engine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Engine]:
    """The demo candidate's data directory, with an internship offer applied to outside."""
    (tmp_path / "profile.yaml").write_text(profile_without_cv_sources())
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    eng = open_database(tmp_path)
    with Session(eng) as session, session.begin():
        offer = Offer(
            user_id=1, url=OFFER_URL, title="Data engineer", company="Pivoine Analytics",
            contract="Stage", state="accepted", description="Un stage dans notre équipe à Lyon.",
        )  # fmt: skip
        session.add(offer)
        session.flush()
        session.add(Application(user_id=1, offer_id=offer.id, state="created"))
    yield eng
    eng.dispose()


@pytest.fixture
def files(tmp_path: Path) -> dict[str, Path]:
    (folder := tmp_path / "outside").mkdir()
    made = {"cv": folder / CV, "letter": folder / "Lettre_de_motivation_Jeanne_Dupont.pdf",
            "answers": folder / "reponses.json"}  # fmt: skip
    made["cv"].write_bytes(text_pdf("Jeanne Dupont", TITLE, "Lyon"))
    made["letter"].write_bytes(text_pdf(*LETTER))
    made["answers"].write_text(json.dumps(ANSWERS))
    return made


def _run(command: str, files: dict[str, Path], backend: FakeBackend | None = None) -> None:
    argv = [command, "--offer-url", OFFER_URL, *(f"--{key}={file}" for key, file in files.items())]
    main(argv, runner=AgentRunner(backend) if backend else None)


def test_the_review_agent_gets_the_files_against_the_offer_and_a_blocking_problem_exits_1(
    engine: Engine, files: dict[str, Path], capsys: pytest.CaptureFixture[str]
):
    clean = FakeBackend([review_ok()])
    _run("check", files, clean)
    problem = {"severity": "blocking", "field": "Lettre", "message": "La lettre parle d'un CDI."}
    with pytest.raises(SystemExit) as exit:
        _run("check", files, FakeBackend([review_ok(problem)]))

    payload = json.loads(clean.specs[0].input)
    assert (clean.specs[0].name, clean.specs[0].model) == ("review", REVIEW_MODEL)
    assert payload["offer"]["company"] == "Pivoine Analytics"
    assert payload["profile"]["identity"]["first_name"] == "Jeanne" and payload["profile"]["facts"]
    assert payload["attachments"]["cv"] == {"title_line": TITLE, "file": CV}
    assert all(line in payload["attachments"]["cover_letter"]["text"] for line in LETTER)
    assert payload["sent_answers"]["questions"] == ANSWERS["questions"]
    assert exit.value.code == 1
    assert "La lettre parle d'un CDI." in capsys.readouterr().out
    with Session(engine) as session:
        assert len(session.scalars(select(AgentRun.application_id)).all()) == 2


@pytest.mark.parametrize(
    ("contract", "title_line", "names", "found"),
    [
        ("Stage", "Data engineer", (CV,), "Stage 6 mois"),
        ("Stage", "Data engineer · Alternance 12 mois", (CV,), "Stage 6 mois"),
        ("Stage", "Data engineer H/F · Stage 6 mois", (CV,), "gender marker"),
        ("Stage", "Data engineer Pivoine Analytics · Stage 6 mois", (CV,), "company"),
        ("Stage", "Data engineer CDI · Stage 6 mois", (CV,), "contract word"),
        ("CDI", TITLE, (CV,), "contract word"),
        ("Stage", TITLE, ("cv.pdf",), CV),
        ("Stage", TITLE, (CV, "Lettre.pdf"), "Lettre_de_motivation_"),
    ],
)  # fmt: skip
def test_code_blocks_a_wrong_title_line_or_file_name_with_no_model_problem(
    engine: Engine, files: dict[str, Path], capsys: pytest.CaptureFixture[str], contract: str,
    title_line: str, names: tuple[str, ...], found: str,
):  # fmt: skip
    with Session(engine) as session, session.begin():
        session.scalars(select(Offer)).one().contract = contract
    checked = {"cv": files["cv"].rename(files["cv"].with_name(names[0]))}
    checked["cv"].write_bytes(text_pdf("Jeanne Dupont", title_line, "Lyon"))
    if len(names) > 1:
        checked["letter"] = files["letter"].rename(files["letter"].with_name(names[1]))

    with pytest.raises(SystemExit) as exit:
        _run("check", checked, FakeBackend([review_ok()]))

    assert exit.value.code == 1
    assert found in capsys.readouterr().out
    with pytest.raises(SystemExit, match="applai check"):
        _run("sent", checked)


@pytest.mark.parametrize(
    ("contract", "title_line"),
    [("Stage", "Data engineer · 6-month internship"), (None, "Data engineer"),
     (None, "Data engineer · 12-month apprenticeship")],
)  # fmt: skip
def test_a_cv_applai_renders_is_not_blocked_in_the_other_language_or_with_no_contract(
    engine: Engine, files: dict[str, Path], contract: str | None, title_line: str
):
    with Session(engine) as session, session.begin():
        offer = session.scalars(select(Offer)).one()
        offer.contract = contract
        if contract is None:
            offer.description = "Un poste dans notre équipe à Lyon."  # names no contract
    files["cv"].write_bytes(text_pdf("Jeanne Dupont", title_line, "Lyon"))

    _run("check", files, FakeBackend([review_ok()]))
    _run("sent", files)


def test_one_file_given_as_cv_and_letter_is_refused_with_a_message(
    engine: Engine, files: dict[str, Path]
):
    with pytest.raises(SystemExit, match="twice"):
        _run("check", {"cv": files["cv"], "letter": files["cv"]}, FakeBackend([review_ok()]))


def test_sent_keeps_the_files_checked_and_refuses_one_changed_since(
    tmp_path: Path, engine: Engine, files: dict[str, Path]
):
    _run("check", files, FakeBackend([review_ok()]))
    _run("sent", files)
    files["cv"].write_bytes(text_pdf("Jeanne Dupont", TITLE, "Paris"))

    with pytest.raises(SystemExit, match=rf"{CV}.*applai check"):
        _run("sent", files)

    kept = tmp_path / "applications" / "1" / "sent"
    assert {path.name for path in kept.iterdir()} == {"answers.json", "cover_letter.pdf", "cv.pdf"}
    assert b"Paris" not in (kept / "cv.pdf").read_bytes()


def test_a_review_agent_failure_records_no_hash_and_a_second_run_checks_again(
    engine: Engine, files: dict[str, Path]
):
    failing = FakeBackend([AgentError("review", FailureKind.TIMEOUT)])
    with pytest.raises(SystemExit, match="review failed: timeout") as exit:
        _run("check", files, failing)

    assert exit.value.code not in (0, None)
    with Session(engine) as session:
        assert session.scalars(select(AgentRun.outcome)).all() == ["timeout"]
    with pytest.raises(SystemExit, match="applai check"):
        _run("sent", files)
    _run("check", files, FakeBackend([review_ok()]))
    _run("sent", files)


def test_two_overlapping_checks_of_one_application_keep_both_sets_of_hashes(
    tmp_path: Path, engine: Engine, files: dict[str, Path]
):
    other = files | {"cv": tmp_path / "other" / CV}  # another CV, checked at the same time
    other["cv"].parent.mkdir()
    other["cv"].write_bytes(text_pdf("Jeanne Dupont", TITLE, "Paris"))
    hold = threading.Event()
    backends = [FakeBackend([review_ok()], hold), FakeBackend([review_ok()], hold)]

    with ThreadPoolExecutor(2) as pool:
        runs = [pool.submit(_run, "check", checked, backend)
                for checked, backend in zip((files, other), backends, strict=True)]  # fmt: skip
        both_at_review = all(backend.started.wait(10) for backend in backends)
        hold.set()
        assert both_at_review
        for run in runs:
            run.result(timeout=10)

    _run("sent", files)
    _run("sent", other)


def test_check_drops_a_suggested_title_correct_refuses_and_shows_one_it_accepts(
    engine: Engine, files: dict[str, Path], capsys: pytest.CaptureFixture[str]
):
    def wrong(title: str) -> dict[str, str]:
        return {"severity": "blocking", "field": "CV", "message": "Titre faux.",
                "suggested_title": title}  # fmt: skip

    with pytest.raises(SystemExit):
        _run("check", files, FakeBackend([review_ok(wrong("Data engineer H/F"), wrong("Data"))]))

    out = capsys.readouterr().out
    assert "Titre suggéré écarté, « Corriger » le refuse : holds two forms" in out
    assert "Data engineer H/F" not in out and "Titre suggéré : « Data »." in out
