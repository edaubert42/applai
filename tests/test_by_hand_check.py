"""« Vérifier » on a by-hand application: applAI checks the CV and letter it renders, as applai
check does, before the candidate downloads them. The real app, database and CLI; models mocked."""

import io
import json
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml
from demo_candidate import data_dir as data_dir  # fixture
from fastapi.testclient import TestClient
from generated_letters import ASK_LETTER, LETTER, NOON, judge_result, letter_result
from helpers import offline_client
from pypdf import PdfReader
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.app import create_app
from applai.cli import main
from applai.database import open_database
from applai.form.review.agent import REVIEW_MODEL
from applai.models import AgentRun, Application, Offer
from applai.watch.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
URL = "https://jobs.example.org/pivoine/data-engineer-stage"
CV_QUERY = {"title": "Data engineer", "contract": "internship", "lang": "fr", "photo": "false"}
CV_CHOICE = CV_QUERY | {"photo": False}
WRONG_FIGURE = {"severity": "blocking", "field": "Lettre",
                "message": "Les 120 entrepôts sont liés au mauvais fait."}  # fmt: skip
NAMES = {"cv": "CV_Jeanne_Dupont.pdf", "letter": "Lettre_de_motivation_Jeanne_Dupont.pdf"}


def review_ok(*problems: dict[str, str]) -> AgentResult:
    usage = Usage(model=REVIEW_MODEL, duration_ms=90, input_tokens=300, output_tokens=40)
    return AgentResult(output={"problems": list(problems)}, usage=usage)


def drafted(*review: AgentResult | Exception) -> list[AgentResult | Exception]:
    """The runs of a letter generated, then of the reviews given."""
    return [letter_result(*LETTER), judge_result(True, True, True), *review]


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    """A fictional internship at Pivoine Analytics, applied to by hand: application 1."""
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=URL, title="Data engineer", company="Pivoine Analytics",
                      contract="Stage", description="Un stage dans notre équipe à Lyon.",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        session.add(Application(user_id=1, offer_id=offer.id, state="created", by_hand_at=NOON))
    yield engine
    engine.dispose()


def _client(data_dir: Path, backend: FakeBackend, now: list[datetime] | None = None) -> TestClient:
    clock = now or [NOON]
    watch = Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: clock[0])
    return TestClient(app, base_url="http://127.0.0.1")


def _generate(client: TestClient) -> dict[str, Any]:
    response = client.post("/api/applications/1/generate", json=ASK_LETTER)
    assert response.status_code == 200, response.text
    return response.json()["answers"][0]


def _check(client: TestClient) -> Any:
    return client.post("/api/applications/1/check", json=CV_CHOICE)


def _download(client: TestClient, folder: Path, cv: dict[str, str] = CV_QUERY) -> dict[str, Path]:
    """The CV and letter downloaded from the by-hand screen, saved under the names applAI gives."""
    responses = {"cv": client.get("/api/applications/1/cv", params=cv),
                 "letter": client.get("/api/applications/1/files/cover_letter")}  # fmt: skip
    folder.mkdir(exist_ok=True)
    for key, response in responses.items():
        assert response.status_code == 200, response.text
        (folder / NAMES[key]).write_bytes(response.content)
    return {key: folder / name for key, name in NAMES.items()}


def _sent(files: dict[str, Path]) -> None:
    main(["sent", "--offer-url", URL, *(f"--{key}={path}" for key, path in files.items())])


def _checked(engine: Engine) -> list[str] | None:
    with Session(engine) as session:
        return session.get_one(Application, 1).checked_files


def _text(path: Path) -> str:
    return " ".join(PdfReader(io.BytesIO(path.read_bytes())).pages[0].extract_text().split())


def test_a_letter_the_review_agent_blocks_answers_its_problem_and_nothing_is_recorded(
    tmp_path: Path, data_dir: Path, engine: Engine
):
    backend = FakeBackend(drafted(review_ok(WRONG_FIGURE)))
    with _client(data_dir, backend) as client:
        letter = _generate(client)
        checked = _check(client)
        files = _download(client, tmp_path / "downloaded")

    assert checked.status_code == 200, checked.text
    assert checked.json() == {"problems": [WRONG_FIGURE], "cv": CV_CHOICE, "letter": letter["text"]}
    review = backend.specs[-1]
    assert review.name == "review"
    attached = json.loads(review.input)["attachments"]
    assert attached["cv"] == {"file": NAMES["cv"], "title_line": "Data engineer · Stage 6 mois"}
    assert "120 entrepôts" in attached["cover_letter"]["text"]
    assert _checked(engine) is None
    assert not (data_dir / "applications" / "1" / "checked").exists()
    with pytest.raises(SystemExit, match="applai check"):
        _sent(files)


def test_the_check_gives_the_base_answers_without_the_salary_the_address_and_the_disability(
    data_dir: Path, engine: Engine
):
    path = data_dir / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    withheld = ("salary_expectation", "street", "postal_code", "disability")
    profile["base_answers"] |= {name: {"fr": "Réservé.", "en": "Réservé."} for name in withheld}
    path.write_text(yaml.safe_dump(profile, allow_unicode=True), encoding="utf-8")
    backend = FakeBackend(drafted(review_ok()))
    with _client(data_dir, backend) as client:
        _generate(client)
        assert _check(client).status_code == 200

    review = backend.specs[-1]
    sent = json.loads(review.input)["profile"]["base_answers"]
    assert set(sent) == {"pitch", "availability", "work_authorization"}
    assert "Réservé." not in review.input


def test_a_cv_and_letter_with_no_blocking_problem_are_recorded_and_applai_sent_keeps_them(
    tmp_path: Path, data_dir: Path, engine: Engine
):
    warning = {"severity": "warning", "field": "CV", "message": "Le titre est long."}
    backend = FakeBackend(drafted(review_ok(warning)))
    with _client(data_dir, backend) as client:
        _generate(client)
        checked = _check(client)
        files = _download(client, tmp_path / "downloaded")

    assert checked.json()["problems"] == [warning]
    assert len(_checked(engine) or []) == 2
    _sent(files)  # no applai check ran
    kept = data_dir / "applications" / "1" / "sent"
    assert (kept / "cv.pdf").read_bytes() == files["cv"].read_bytes()
    assert (kept / "cover_letter.pdf").read_bytes() == files["letter"].read_bytes()


def test_a_review_agent_failure_answers_502_records_nothing_and_a_retry_checks_again(
    tmp_path: Path, data_dir: Path, engine: Engine
):
    failing = AgentError("review", FailureKind.TIMEOUT)
    backend = FakeBackend(drafted(failing, review_ok()))
    with _client(data_dir, backend) as client:
        _generate(client)
        failed = _check(client)
        files = _download(client, tmp_path / "before")
        with pytest.raises(SystemExit, match="applai check"):
            _sent(files)
        assert _checked(engine) is None
        assert not (data_dir / "applications" / "1" / "checked").exists()
        retried = _check(client)
        files = _download(client, tmp_path / "after")

    assert (failed.status_code, retried.status_code) == (502, 200)
    assert "review failed: timeout" in failed.json()["detail"]
    with Session(engine) as session:
        outcomes = [run.outcome for run in session.query(AgentRun).filter_by(agent="review")]
    assert outcomes == ["timeout", "ok"]
    _sent(files)


def test_a_checked_letter_downloaded_the_next_day_is_the_one_checked_and_applai_sent_keeps_it(
    tmp_path: Path, data_dir: Path, engine: Engine
):
    now = [NOON]
    with _client(data_dir, FakeBackend(drafted(review_ok())), now) as client:
        _generate(client)
        assert _check(client).status_code == 200
        now[0] = NOON + timedelta(days=1)
        files = _download(client, tmp_path / "next-day")

    assert "20 novembre 2026" in _text(files["letter"])
    _sent(files)


def test_a_letter_edited_or_another_cv_after_the_check_is_rendered_again_and_not_recorded(
    tmp_path: Path, data_dir: Path, engine: Engine
):
    with _client(data_dir, FakeBackend(drafted(review_ok()))) as client:
        letter = _generate(client)
        assert _check(client).status_code == 200
        recorded = _checked(engine)
        other_cv = _download(client, tmp_path / "other-cv", CV_QUERY | {"title": "AI Engineer"})
        edited = f"Madame, Monsieur,\n\n{LETTER[0]} Pivoine Analytics m'attire."
        edit = {"decision": "edit", "text": edited}
        assert client.post(f"/api/applications/1/draft/{letter['id']}", json=edit).is_success
        files = _download(client, tmp_path / "edited")

    assert "AI Engineer" in _text(other_cv["cv"])
    assert "m'attire" in _text(files["letter"])
    assert _checked(engine) == recorded
    with pytest.raises(SystemExit, match=f"{NAMES['cv']} was not checked"):
        _sent(other_cv)
    with pytest.raises(SystemExit, match=f"{NAMES['letter']} was not checked"):
        _sent(files)


def test_with_no_letter_yet_the_cv_alone_is_checked_and_recorded(
    tmp_path: Path, data_dir: Path, engine: Engine
):
    with _client(data_dir, FakeBackend([review_ok()])) as client:
        checked = _check(client)
        cv = client.get("/api/applications/1/cv", params=CV_QUERY)

    assert checked.json() == {"problems": [], "cv": CV_CHOICE, "letter": None}
    (tmp_path / NAMES["cv"]).write_bytes(cv.content)
    _sent({"cv": tmp_path / NAMES["cv"]})


def test_a_letter_over_a_page_answers_422_with_no_review_and_nothing_recorded(
    data_dir: Path, engine: Engine
):
    backend = FakeBackend(drafted(review_ok()))
    long = "Madame, Monsieur,\n\n" + "\n\n".join([" ".join(["entrepôts"] * 90)] * 8)
    with _client(data_dir, backend) as client:
        letter = _generate(client)
        edit = {"decision": "edit", "text": long}
        assert client.post(f"/api/applications/1/draft/{letter['id']}", json=edit).is_success
        checked = _check(client)

    assert checked.status_code == 422 and "pages" in checked.json()["detail"]
    assert [spec.name for spec in backend.specs].count("review") == 0
    assert _checked(engine) is None


def test_a_second_check_while_one_runs_answers_409_and_the_first_is_recorded(
    data_dir: Path, engine: Engine
):
    hold = threading.Event()
    backend = FakeBackend([review_ok(), review_ok()], hold)
    with _client(data_dir, backend) as client, ThreadPoolExecutor() as pool:
        running = pool.submit(_check, client)
        try:
            assert backend.started.wait(10)
            second = _check(client)
        finally:
            hold.set()
        assert (running.result(10).status_code, second.status_code) == (200, 409)

    assert len(backend.specs) == 1 and len(_checked(engine) or []) == 1


def test_a_check_is_refused_for_an_application_not_by_hand(data_dir: Path, engine: Engine):
    with Session(engine) as session, session.begin():
        session.get_one(Application, 1).by_hand_at = None
    backend = FakeBackend([review_ok()])
    with _client(data_dir, backend) as client:
        refused = _check(client)

    assert refused.status_code == 409 and backend.specs == []
