"""What was sent outside applAI, kept with its application (applai.form.sent)."""

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from sqlalchemy.orm import Session
from text_pdf import text_pdf

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.cli import main
from applai.database import open_database
from applai.models import Application, Offer

OFFER_URL = "https://jobs.example.org/pivoine/data-engineer"
CV_BYTES = text_pdf("Jeanne Dupont", "Data engineer", "Lyon")
LETTER_BYTES = text_pdf("Jeanne Dupont", "Objet : Candidature au poste de Data engineer")
ANSWERS = {
    "letter": None,
    "questions": [{"label": "Pourquoi nous ?", "answer": "J'ai prevu la charge de 120 entrepots."}],
    "fields": [
        {
            "group": "identity",
            "label": "Prénom",
            "value": "Jeanne",
            "checked": None,
            "required": True,
        },
        {
            "group": "consent",
            "label": "Politique de confidentialité",
            "value": "",
            "checked": True,
            "required": True,
        },
    ],
    "notes": ["Salaire non demandé."],
}


@pytest.fixture
def data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "data"
    directory.mkdir()
    (directory / "profile.yaml").write_text(profile_without_cv_sources())
    monkeypatch.setenv("APPLAI_DATA_DIR", str(directory))
    return directory


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    eng = open_database(data_dir)
    yield eng
    eng.dispose()


@pytest.fixture
def client(data_dir: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(data_dir, frontend_dir=data_dir / "none")
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


@pytest.fixture
def sources(tmp_path: Path) -> dict[str, Path]:
    """The files apply-jobs sent, in its own folder."""
    folder = tmp_path / "offers" / "pivoine-data-engineer"
    folder.mkdir(parents=True)
    files = {"cv": folder / "CV_Jeanne_Dupont.pdf",
             "letter": folder / "Lettre_de_motivation_Jeanne_Dupont.pdf"}  # fmt: skip
    files["cv"].write_bytes(CV_BYTES)
    files["letter"].write_bytes(LETTER_BYTES)
    files["answers"] = folder / "reponses.json"
    files["answers"].write_text(json.dumps(ANSWERS))
    return files


def _sent_application(engine: Engine, url: str = OFFER_URL, user_id: int = 1) -> int:
    """An application sent outside applAI: no form, no fill plan."""
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id, url=url, title="Data engineer", company="Pivoine Analytics",
            state="accepted",
        )  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=user_id, offer_id=offer.id, state="sent")
        session.add(application)
        session.flush()
        return application.id


def _keep(sources: dict[str, Path], url: str = OFFER_URL, *only: str) -> None:
    """applai check, with no problem found, then applai sent, as the candidate runs them."""
    argv = ["--offer-url", url]
    for name in only or ("cv", "letter", "answers"):
        argv += [f"--{name}", str(sources[name])]
    usage = Usage(model="claude-sonnet-5-5", duration_ms=90, input_tokens=300, output_tokens=40)
    clean = AgentResult(output={"problems": []}, usage=usage)
    main(["check", *argv], runner=AgentRunner(FakeBackend([clean])))
    main(["sent", *argv])


def test_the_sent_cv_letter_and_answers_are_kept_and_shown_on_the_application(
    engine: Engine, client: TestClient, sources: dict[str, Path]
):
    application_id = _sent_application(engine)

    _keep(sources)
    _keep(sources)  # again: the same files, nothing doubled

    review = client.get(f"/api/applications/{application_id}/review").json()
    assert review["sent_files"] == ["cv", "cover_letter"]
    assert review["answers"] == ANSWERS
    cv = client.get(f"/api/applications/{application_id}/files/cv")
    letter = client.get(f"/api/applications/{application_id}/files/cover_letter")
    assert (cv.status_code, cv.content) == (200, CV_BYTES)
    assert cv.headers["content-type"] == "application/pdf"
    assert (letter.status_code, letter.content) == (200, LETTER_BYTES)


def test_an_application_with_nothing_kept_shows_no_sent_files(
    engine: Engine, client: TestClient, sources: dict[str, Path]
):
    application_id = _sent_application(engine)
    cv_only = _sent_application(engine, url="https://jobs.example.org/pivoine/analyst")
    _keep(sources, "https://jobs.example.org/pivoine/analyst", "cv")

    review = client.get(f"/api/applications/{application_id}/review").json()
    assert (review["sent_files"], review["answers"]) == ([], None)
    assert client.get(f"/api/applications/{application_id}/files/cv").status_code == 404
    only = client.get(f"/api/applications/{cv_only}/review").json()
    assert (only["sent_files"], only["answers"]) == (["cv"], None)
    assert client.get(f"/api/applications/{cv_only}/files/cover_letter").status_code == 404


def test_an_offer_url_with_no_application_of_the_candidate_keeps_nothing(
    data_dir: Path, engine: Engine, sources: dict[str, Path]
):
    _sent_application(engine, url="https://jobs.example.org/pivoine/other", user_id=2)

    with pytest.raises(SystemExit, match="no application"):
        _keep(sources)
    with pytest.raises(SystemExit, match="no application"):
        _keep(sources, "https://jobs.example.org/pivoine/other")

    assert not (data_dir / "applications").exists()


def test_a_cv_that_is_not_a_pdf_keeps_nothing_and_a_retry_keeps_all(
    data_dir: Path, engine: Engine, sources: dict[str, Path]
):
    application_id = _sent_application(engine)
    sources["cv"].write_text("not a PDF")

    with pytest.raises(SystemExit, match="not a PDF"):
        _keep(sources)

    sent = data_dir / "applications" / str(application_id) / "sent"
    assert not sent.exists() or list(sent.iterdir()) == []
    sources["cv"].write_bytes(CV_BYTES)
    _keep(sources)
    assert sorted(path.name for path in sent.iterdir()) == [
        "answers.json", "cover_letter.pdf", "cv.pdf",
    ]  # fmt: skip


def test_a_missing_source_file_keeps_nothing(
    data_dir: Path, engine: Engine, sources: dict[str, Path]
):
    _sent_application(engine)
    sources["letter"].unlink()

    with pytest.raises(SystemExit, match=r"Lettre_de_motivation_Jeanne_Dupont\.pdf"):
        _keep(sources)

    assert not (data_dir / "applications").exists()


@pytest.mark.parametrize(
    "answers",
    [
        "not JSON",
        json.dumps({**ANSWERS, "fields": [{"group": "hobbies", "label": "Fun", "value": "x"}]}),
        json.dumps({**ANSWERS, "questions": [{"label": "Pourquoi nous ?"}]}),
    ],
)
def test_answers_that_do_not_match_the_format_keep_nothing_and_a_retry_keeps_all(
    data_dir: Path, engine: Engine, sources: dict[str, Path], answers: str
):
    application_id = _sent_application(engine)
    sources["answers"].write_text(answers)

    with pytest.raises(SystemExit, match=r"reponses\.json"):
        _keep(sources)

    sent = data_dir / "applications" / str(application_id) / "sent"
    assert not sent.exists() or list(sent.iterdir()) == []
    sources["answers"].write_text(json.dumps(ANSWERS))
    _keep(sources)
    assert (sent / "answers.json").is_file()
