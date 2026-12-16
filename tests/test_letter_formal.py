"""A very formal company's letter closes formally; the letter's recipient block has the offer's
street address when the page gave one."""

import io
import re
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from letters import padded
from pypdf import PdfReader
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_filling import (  # type: ignore[import-not-found]
    EXTENSION_ID,
    IDENTITY,
    NOON,
    _application,  # pyright: ignore[reportPrivateUsage]
    _field,  # pyright: ignore[reportPrivateUsage]
)
from test_letter import ENGLISH, _in_order  # type: ignore[import-not-found]

from applai.agents import AgentError, AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.form.filling import plan_fill
from applai.models import AgentRun, Application, DraftAnswer, Offer
from applai.profile import load_profile
from applai.texts.correct import AnswerDecision, AnswerRequest, check_answers, decide, set_formal
from applai.texts.drafting import DraftingError, draft_application, redraft_short_letter
from applai.watch.scan import Watch

FORMAL = {"fr": "Je vous prie d'agréer, Madame, Monsieur, mes salutations distinguées.",
          "en": "Yours faithfully,"}  # fmt: skip
USUAL = {"fr": "Cordialement,", "en": "Kind regards,"}
DEMO_DIR = Path("demo/candidate")
ADDRESS = "10 rue de l'Exemple, 75000 Paris"
LETTER_FIELD = _field("Lettre de motivation", "file")  # a copy: Filling attaches it as a PDF
JUDGED = AgentResult(output={"verdicts": [{"supported": True, "reason": None}] * 3},
                     usage=Usage(model="claude-haiku-5-5"))  # fmt: skip


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    write_profile_without_cv_sources(tmp_path)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _drafted(formal: bool | None) -> AgentResult:
    """What Opus answers for a letter; without the formal answer when formal is None."""
    body = padded([[{"text": "Votre suivi des prêts m'intéresse.", "facts": ["F1"]}]] * 3)
    output: dict[str, Any] = {"answers": {}, "cover_letter": body}
    if formal is not None:
        output["formal"] = formal
    return AgentResult(output=output, usage=Usage(model="claude-opus-5-5"))


def _form_captured(engine: Engine, lang: str, **offer: Any) -> int:
    values = {"description": ENGLISH if lang == "en" else None, **offer}
    fields = [*IDENTITY, LETTER_FIELD.copy()]
    return _application(engine, fields, state="form_captured", offer_values=values)


def _draft(engine: Engine, application_id: int, results: list[AgentResult]) -> FakeBackend:
    backend = FakeBackend(results)
    profile = load_profile(DEMO_DIR)
    draft_application(AgentRunner(backend), engine, application_id, profile)
    return backend


def _letter(engine: Engine, application_id: int) -> DraftAnswer:
    with Session(engine) as session:
        return session.scalars(select(DraftAnswer)).one()


def _pdf_text(data_dir: Path, engine: Engine, application_id: int) -> str:
    """Accept the letter, check the answers, fill: the text of the letter's PDF."""
    with Session(engine) as session, session.begin():
        letter = session.scalars(select(DraftAnswer)).one()
        if letter.status == "pending":
            decide(session, 1, application_id, letter.id,
                   AnswerRequest(decision=AnswerDecision.ACCEPT))  # fmt: skip
        check_answers(session, 1, application_id)
    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id,
              load_profile(data_dir), clock=lambda: NOON)  # fmt: skip
    path = data_dir / "applications" / str(application_id) / "cover_letter.pdf"
    return PdfReader(io.BytesIO(path.read_bytes())).pages[0].extract_text()


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_a_letter_drafted_as_formal_ends_with_the_formal_closing_in_its_pdf(
    data_dir: Path, engine: Engine, lang: str
):
    application_id = _form_captured(engine, lang)
    _draft(engine, application_id, [_drafted(True), JUDGED])

    text = _pdf_text(data_dir, engine, application_id)

    _in_order(text, FORMAL[lang], "Jeanne Dupont")
    assert USUAL[lang] not in text and _letter(engine, application_id).formal


@pytest.mark.parametrize("lang", ["fr", "en"])
def test_a_letter_drafted_as_not_formal_keeps_the_usual_closing(
    data_dir: Path, engine: Engine, lang: str
):
    application_id = _form_captured(engine, lang)
    _draft(engine, application_id, [_drafted(False), JUDGED])

    text = _pdf_text(data_dir, engine, application_id)

    assert USUAL[lang] in text and FORMAL[lang] not in text
    assert not _letter(engine, application_id).formal


def _client(data_dir: Path) -> tuple[TestClient, FakeBackend]:
    backend = FakeBackend([])
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1"), backend


@pytest.mark.parametrize("edited", [False, True])
def test_switching_formal_in_review_changes_the_closing_without_redrafting(
    data_dir: Path, engine: Engine, edited: bool
):
    application_id = _form_captured(engine, "fr")
    _draft(engine, application_id, [_drafted(False), JUDGED])
    answer = _letter(engine, application_id)
    client, backend = _client(data_dir)
    url = f"/api/applications/{application_id}/draft/{answer.id}"
    with client:
        if edited:
            body = {"decision": "edit", "text": answer.text + "\n(relu)"}
            assert client.post(url, json=body).status_code == 200
        switched = client.post(f"{url}/formal", json={"formal": True})
        shown = client.get(f"/api/applications/{application_id}/draft").json()["answers"][0]

    assert switched.status_code == 200 and switched.json()["formal"] is True
    assert shown["formal"] is True and FORMAL["fr"] in (shown["edited_text"] or shown["text"])
    assert backend.specs == []  # no redraft
    _in_order(_pdf_text(data_dir, engine, application_id), FORMAL["fr"], "Jeanne Dupont")


def test_switching_formal_back_restores_the_usual_closing(data_dir: Path, engine: Engine):
    application_id = _form_captured(engine, "en")
    _draft(engine, application_id, [_drafted(True), JUDGED])
    answer = _letter(engine, application_id)
    client, _ = _client(data_dir)

    with client:
        back = client.post(
            f"/api/applications/{application_id}/draft/{answer.id}/formal", json={"formal": False}
        )

    assert back.status_code == 200 and not back.json()["formal"]
    assert USUAL["en"] in back.json()["text"] and FORMAL["en"] not in back.json()["text"]


def test_a_question_has_no_formal_choice(data_dir: Path, engine: Engine):
    fields = [*IDENTITY, _field("Pourquoi nous ?", "textarea")]
    application_id = _application(engine, fields, state="drafted")
    with Session(engine) as session, session.begin():
        row = DraftAnswer(user_id=1, application_id=application_id, kind="question",
                          field_index=6, label="Pourquoi nous ?", sentences=[],
                          text="Oui.")  # fmt: skip
        session.add(row)
        session.flush()
        answer_id = row.id
    client, _ = _client(data_dir)

    with client:
        refused = client.post(
            f"/api/applications/{application_id}/draft/{answer_id}/formal", json={"formal": True}
        )

    assert refused.status_code == 409


def test_a_draft_without_the_formal_answer_stores_no_letter_and_a_retry_drafts_once(
    engine: Engine,
):
    application_id = _form_captured(engine, "fr")
    backend = FakeBackend([_drafted(None), _drafted(True), JUDGED])
    runner = AgentRunner(backend)
    profile = load_profile(DEMO_DIR)

    with pytest.raises(AgentError):
        draft_application(runner, engine, application_id, profile)
    with Session(engine) as session:
        failed = session.get_one(Application, application_id)
        assert (failed.state, failed.draft_error is not None) == ("form_captured", True)
        assert session.scalars(select(DraftAnswer)).all() == []
        assert [run.outcome for run in session.scalars(select(AgentRun))][-1] != "ok"

    draft_application(runner, engine, application_id, profile)

    assert [spec.name for spec in backend.specs] == ["drafting", "drafting", "drafting_judge"]
    assert _letter(engine, application_id).formal


def test_the_recipient_block_shows_the_offers_address_under_the_company(
    data_dir: Path, engine: Engine
):
    application_id = _form_captured(engine, "fr", address=ADDRESS)
    _draft(engine, application_id, [_drafted(False), JUDGED])

    text = _pdf_text(data_dir, engine, application_id)

    _in_order(text, "Pivoine Analytics", ADDRESS, "Objet :")


def test_an_offer_with_no_stored_address_keeps_the_recipient_block_as_it_was(
    data_dir: Path, engine: Engine
):
    application_id = _form_captured(engine, "fr")
    _draft(engine, application_id, [_drafted(False), JUDGED])
    with Session(engine) as session:
        assert session.scalars(select(Offer)).one().address is None

    text = _pdf_text(data_dir, engine, application_id)

    assert re.search(r"Pivoine Analytics\s+Objet :", text)


def test_a_switch_made_while_the_short_version_is_drafted_is_kept_and_nothing_is_replaced(
    engine: Engine,
):
    application_id = _form_captured(engine, "fr")
    _draft(engine, application_id, [_drafted(False), JUDGED])
    answer = _letter(engine, application_id)
    shorter = padded([[{"text": "Votre équipe m'intéresse.", "facts": ["F1"]}]] * 3, 175)
    short = AgentResult(output={"answers": {}, "cover_letter": shorter, "formal": False},
                        usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    hold = threading.Event()
    backend = FakeBackend([short, JUDGED], hold=hold)
    outcome: list[BaseException] = []

    def redraft() -> None:
        try:
            redraft_short_letter(AgentRunner(backend), engine, answer.id, load_profile(DEMO_DIR))
        except DraftingError as error:
            outcome.append(error)

    thread = threading.Thread(target=redraft)
    thread.start()
    assert backend.started.wait(10)
    with Session(engine) as session, session.begin():
        set_formal(session, 1, application_id, answer.id, True)
    hold.set()
    thread.join(10)

    kept = _letter(engine, application_id)
    assert len(outcome) == 1 and kept.formal and FORMAL["fr"] in kept.text
    assert kept.text.split("\n\n")[1:-1] == answer.text.split("\n\n")[1:-1]  # not the short one
