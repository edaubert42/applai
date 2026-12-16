"""A form with a free slot for a cover letter gets a drafted letter there, and Review blocks the
slot left empty after the fill, so the form gate refuses it (#823)."""

import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from letters import padded
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.database import open_database
from applai.form.review_form import REVIEW_MODEL, review_form
from applai.models import Application, DraftAnswer, Label, Offer, StateChange
from applai.profile import load_profile
from applai.texts.drafting import draft_application
from applai.watch.scan import Watch

EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
WHY_TEXT = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
LETTER_TEXT = "Le suivi des prêts de Pivoine Analytics m'intéresse."
CV_FILE, LETTER_FILE = "CV_Jeanne_Dupont.pdf", "Lettre_de_motivation_Jeanne_Dupont.pdf"


def _field(label: str, kind: str, required: bool = False) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": required, "options": []}


NAME = _field("Nom complet", "text", True)
CV = _field("CV", "file", True)
WHY = _field("Pourquoi Pivoine Analytics ?", "textarea", True)
COVER_LETTER = _field("Cover letter", "file")
ADDITIONAL = _field("Additional documents", "file")
OTHER_DOCUMENTS = _field("Other documents", "file")
PORTFOLIO = _field("Portfolio", "file")


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    profile = profile_without_cv_sources()
    (tmp_path / "profile.yaml").write_text(f"{profile}\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(b"%PDF-1.4 fictional CV of Jeanne Dupont")
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _client(data_dir: Path, backend: FakeBackend) -> TestClient:
    watch = Watch(http=httpx2.Client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _application(engine: Engine, fields: list[dict[str, Any]], state: str, **more: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title="Data engineer", company="Pivoine Analytics",
                      description="Pipelines Python.", state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state,
                                  form_url="https://jobs.lever.co/pivoine/1/apply",
                                  form_fields=fields, **more)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _drafted(questions: list[int], letter: bool) -> list[AgentResult]:
    """Drafting's run, answering questions and writing a letter or not, then the judge's."""
    output: dict[str, Any] = {"answers": {str(i): [{"text": WHY_TEXT, "facts": ["F3"]}]
                                          for i in questions}}  # fmt: skip
    sentences = len(questions)
    if letter:
        output["formal"] = False
        output["cover_letter"] = padded([[{"text": LETTER_TEXT, "facts": ["F1"]}]] * 3)
        sentences += 3
    judged = {"verdicts": [{"supported": True, "reason": None}] * sentences}
    return [AgentResult(output=output, usage=Usage(model="claude-opus-5-5")),
            AgentResult(output=judged, usage=Usage(model="claude-haiku-5-5"))]  # fmt: skip


def _draft_and_plan(
    data_dir: Path, engine: Engine, fields: list[dict[str, Any]], results: list[AgentResult]
) -> tuple[FakeBackend, dict[int, str], dict[int, tuple[str, Any]]]:
    """Through the app: draft the captured form, accept every answer, close the answers gate,
    which plans the fill. The model's calls, each answer's kind by field, the plan."""
    application_id = _application(engine, fields, "form_captured")
    backend = FakeBackend(results)
    path = f"/api/applications/{application_id}"
    with _client(data_dir, backend) as client:
        assert client.post(f"{path}/draft").status_code == 202
        for answer in client.get(f"{path}/draft").json()["answers"]:
            decided = client.post(f"{path}/draft/{answer['id']}", json={"decision": "accept"})
            assert decided.status_code == 200
        assert client.post(f"{path}/answers-checked").status_code == 204
    with Session(engine) as session:
        application = session.get_one(Application, application_id)
        assert (application.state, application.fill_error) == ("answers_checked", None)
        kinds = {a.field_index: a.kind for a in session.scalars(select(DraftAnswer))}
        plan = {a["field"]: (a["kind"], a["value"]) for a in application.fill_plan or []}
    return backend, kinds, plan


def test_an_optional_cover_letter_file_field_gets_a_drafted_letter_attached_there(
    data_dir: Path, engine: Engine
):
    _, kinds, plan = _draft_and_plan(data_dir, engine, [NAME, CV, COVER_LETTER],
                                     _drafted([], letter=True))  # fmt: skip

    assert kinds == {2: "cover_letter"}
    assert plan == {0: ("fill", "Jeanne Dupont"), 1: ("attach", "cv"),
                    2: ("attach", "cover_letter")}  # fmt: skip


def test_an_optional_additional_documents_field_gets_a_drafted_letter_attached_there(
    data_dir: Path, engine: Engine
):
    backend, kinds, plan = _draft_and_plan(data_dir, engine, [NAME, CV, WHY, ADDITIONAL],
                                           _drafted([2], letter=True))  # fmt: skip

    assert json.loads(backend.specs[0].input)["cover_letter"]["label"] == ADDITIONAL["label"]
    assert kinds == {2: "question", 3: "cover_letter"}
    assert (plan[1], plan[3]) == (("attach", "cv"), ("attach", "cover_letter"))


def test_open_questions_and_an_optional_cover_letter_field_get_answers_and_a_letter_there(
    data_dir: Path, engine: Engine
):
    _, kinds, plan = _draft_and_plan(data_dir, engine, [NAME, CV, WHY, COVER_LETTER],
                                     _drafted([2], letter=True))  # fmt: skip

    assert kinds == {2: "question", 3: "cover_letter"}
    assert plan == {0: ("fill", "Jeanne Dupont"), 1: ("attach", "cv"), 2: ("fill", WHY_TEXT),
                    3: ("attach", "cover_letter")}  # fmt: skip


def test_a_cover_letter_and_an_other_documents_field_the_letter_goes_to_the_cover_letter(
    data_dir: Path, engine: Engine
):
    fields = [NAME, CV, OTHER_DOCUMENTS, COVER_LETTER]
    _, kinds, plan = _draft_and_plan(data_dir, engine, fields, _drafted([], letter=True))

    assert kinds == {3: "cover_letter"}
    assert plan == {0: ("fill", "Jeanne Dupont"), 1: ("attach", "cv"),
                    3: ("attach", "cover_letter")}  # fmt: skip
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": CV_FILE},
              {"field": 2, "file": None}, {"field": 3, "file": LETTER_FILE}]  # fmt: skip
    assert _reviewed(data_dir, engine, fields, filled, plan)[0] == []


@pytest.mark.parametrize(
    "fields",
    [[NAME, CV], [NAME, CV, PORTFOLIO], [NAME, CV, _field("Resume", "file")]],
    ids=["cv", "portfolio", "second-cv"],
)
def test_a_cv_field_alone_or_with_a_portfolio_gets_no_letter_and_no_problem(
    data_dir: Path, engine: Engine, fields: list[dict[str, Any]]
):
    backend, kinds, plan = _draft_and_plan(data_dir, engine, fields, [])

    assert (backend.specs, kinds) == ([], {})  # no letter drafted: no model call
    assert plan == {0: ("fill", "Jeanne Dupont"), 1: ("attach", "cv")}
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": CV_FILE},
              *([{"field": 2, "file": None}] if len(fields) == 3 else [])]  # fmt: skip
    assert _reviewed(data_dir, engine, fields, filled, plan)[0] == []


def _reviewed(
    data_dir: Path, engine: Engine, fields: list[dict[str, Any]], filled: list[dict[str, Any]],
    plan: dict[int, tuple[str, Any]] | None = None, letter_at: int | None = None,
) -> tuple[list[tuple[str, str, str]], int]:  # fmt: skip
    """Review a filled application of these fields, the model finding nothing: the problems
    kept, and the application's id."""
    fill_plan = [{"field": i, "label": fields[i]["label"], "kind": kind, "value": value}
                 for i, (kind, value) in (plan or {}).items()]  # fmt: skip
    application_id = _application(engine, fields, "filled", filled_fields=filled,
                                  fill_plan=fill_plan)  # fmt: skip
    if letter_at is not None:
        with Session(engine) as session, session.begin():
            session.add(DraftAnswer(user_id=1, application_id=application_id, agent_run_id=None,
                                    kind="cover_letter", field_index=letter_at,
                                    label=fields[letter_at]["label"], sentences=[],
                                    text=LETTER_TEXT, status="accepted"))  # fmt: skip
    clean = AgentResult(output={"problems": []}, usage=Usage(model=REVIEW_MODEL))
    found = review_form(AgentRunner(FakeBackend([clean])), engine, data_dir, application_id,
                        load_profile(data_dir), lambda: NOON)  # fmt: skip
    return [(p.severity, p.field, p.message) for p in found], application_id


def _form_checked(data_dir: Path, application_id: int, note: str | None = None) -> int:
    with _client(data_dir, FakeBackend([])) as client:
        body = {} if note is None else {"note": note}
        return client.post(
            f"/api/applications/{application_id}/form-checked", json=body
        ).status_code


def _state_and_labels(engine: Engine, application_id: int) -> tuple[str, int]:
    with Session(engine) as session:
        state = session.get_one(Application, application_id).state
        return state, len(session.scalars(select(Label)).all())


PLANNED = {0: ("fill", "Jeanne Dupont"), 1: ("attach", "cv"), 2: ("attach", "cover_letter")}


def test_an_optional_letter_field_left_empty_blocks_and_the_form_gate_refuses_it(
    data_dir: Path, engine: Engine
):
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": CV_FILE},
              {"field": 2, "file": None}]  # fmt: skip

    problems, application_id = _reviewed(data_dir, engine, [NAME, CV, COVER_LETTER], filled,
                                         PLANNED, 2)  # fmt: skip

    assert problems == [("blocking", "Cover letter", "letter_missing")]
    assert _form_checked(data_dir, application_id) == 409
    assert _form_checked(data_dir, application_id, "La lettre est jointe, j'ai vérifié.") == 409
    assert _state_and_labels(engine, application_id) == ("reviewed", 0)


def test_the_letter_field_filled_gives_no_problem_and_the_form_gate_passes(
    data_dir: Path, engine: Engine
):
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": CV_FILE},
              {"field": 2, "file": LETTER_FILE}]  # fmt: skip

    problems, application_id = _reviewed(data_dir, engine, [NAME, CV, COVER_LETTER], filled,
                                         PLANNED, 2)  # fmt: skip

    assert problems == []
    assert _form_checked(data_dir, application_id) == 204
    assert _state_and_labels(engine, application_id) == ("form_checked", 1)


def test_a_cover_letter_textarea_left_empty_after_the_fill_blocks_and_names_it(
    data_dir: Path, engine: Engine
):
    fields = [NAME, CV, _field("Cover letter", "textarea")]
    plan = {0: ("fill", "Jeanne Dupont"), 1: ("attach", "cv"), 2: ("fill", LETTER_TEXT)}
    filled = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": CV_FILE},
              {"field": 2, "value": ""}]  # fmt: skip

    problems = _reviewed(data_dir, engine, fields, filled, plan, 2)[0]

    assert problems == [("blocking", "Cover letter", "letter_missing")]


def test_an_optional_cv_field_left_empty_blocks_unless_another_cv_field_took_the_file(
    data_dir: Path, engine: Engine
):
    fields = [NAME, _field("CV", "file"), _field("Resume", "file")]
    empty = [{"field": 0, "value": "Jeanne Dupont"}, {"field": 1, "file": None},
             {"field": 2, "file": None}]  # fmt: skip
    taken = [*empty[:2], {"field": 2, "file": CV_FILE}]

    assert _reviewed(data_dir, engine, fields, empty)[0] == [("blocking", "CV", "cv_missing")]
    assert _reviewed(data_dir, engine, fields, taken)[0] == []


def test_a_lone_generic_file_field_with_open_questions_keeps_the_cv_and_gets_no_letter(
    data_dir: Path, engine: Engine
):
    fields = [NAME, WHY, _field("Documents", "file")]
    backend, kinds, plan = _draft_and_plan(data_dir, engine, fields, _drafted([1], letter=False))

    assert "cover_letter" not in json.loads(backend.specs[0].input)
    assert kinds == {1: "question"}
    assert plan[2] == ("attach", "cv")


def test_a_free_file_field_on_a_later_page_gets_the_letter_when_the_cv_is_on_an_earlier_one(
    data_dir: Path, engine: Engine
):
    fields = [{**NAME, "page": 1}, {**CV, "page": 1}, {**_field("Documents", "file"), "page": 2}]
    application_id = _application(engine, fields, "form_captured")
    with Session(engine) as session, session.begin():  # page 2 posted after the answers gate
        offer_id = session.get_one(Application, application_id).offer_id
        session.add(StateChange(user_id=1, offer_id=offer_id, application_id=application_id,
                                from_state="answers_checked", to_state="form_captured",
                                actor="form_capture"))  # fmt: skip
    backend = FakeBackend(_drafted([], letter=True))
    draft_application(AgentRunner(backend), engine, application_id, load_profile(data_dir),
                      data_dir)  # fmt: skip

    assert json.loads(backend.specs[0].input)["cover_letter"]["label"] == "Documents"
    with Session(engine) as session:
        kinds = {a.field_index: a.kind for a in session.scalars(select(DraftAnswer))}
    assert kinds == {2: "cover_letter"}


# A Workday step's one upload, its input taking several files (#905).
FILES = {**_field("Déposer des fichiers", "file"), "multiple": True}


def _attached(engine: Engine) -> list[tuple[int, str]]:
    """The files the only application's plan attaches, in order, with their field."""
    with Session(engine) as session:
        plan = session.scalars(select(Application.fill_plan)).one() or []
    return [(action["field"], action["value"]) for action in plan if action["kind"] == "attach"]


def test_a_lone_file_field_taking_several_files_gets_the_letter_and_holds_the_cv_first(
    data_dir: Path, engine: Engine
):
    backend, kinds, _ = _draft_and_plan(data_dir, engine, [NAME, WHY, FILES],
                                        _drafted([1], letter=True))  # fmt: skip

    assert json.loads(backend.specs[0].input)["cover_letter"]["label"] == FILES["label"]
    assert kinds == {1: "question", 2: "cover_letter"}
    assert _attached(engine) == [(2, "cv"), (2, "cover_letter")]


def test_a_lone_file_field_taking_one_file_keeps_the_cv_alone(data_dir: Path, engine: Engine):
    one = {**FILES, "multiple": False}
    backend, kinds, _ = _draft_and_plan(data_dir, engine, [NAME, WHY, one],
                                        _drafted([1], letter=False))  # fmt: skip

    assert "cover_letter" not in json.loads(backend.specs[0].input)
    assert kinds == {1: "question"}
    assert _attached(engine) == [(2, "cv")]


def test_a_later_step_whose_lone_field_takes_several_files_gets_the_letter_once_read(
    data_dir: Path, engine: Engine
):
    fields = [{**NAME, "page": 1}, {**FILES, "page": 2}]  # Workday: step 1 read alone at first
    application_id = _application(engine, fields, "form_captured")
    with Session(engine) as session, session.begin():  # step 2 read after the answers gate
        offer_id = session.get_one(Application, application_id).offer_id
        session.add(StateChange(user_id=1, offer_id=offer_id, application_id=application_id,
                                from_state="answers_checked", to_state="form_captured",
                                actor="form_capture"))  # fmt: skip
    backend = FakeBackend(_drafted([], letter=True))
    draft_application(AgentRunner(backend), engine, application_id, load_profile(data_dir),
                      data_dir)  # fmt: skip

    assert json.loads(backend.specs[0].input)["cover_letter"]["label"] == FILES["label"]
    with Session(engine) as session:
        kinds = {a.field_index: a.kind for a in session.scalars(select(DraftAnswer))}
    assert kinds == {1: "cover_letter"}
