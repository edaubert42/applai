"""Filling: the backend plans each field, attaches the CV or a cover letter PDF, and receives
the form the extension filled, never sent (ADR 0003)."""

import base64
import io
import json
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
from demo_profile import profile_without_cv_sources, write_profile_without_cv_sources
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, FakeBackend, Usage
from applai.app import create_app
from applai.correct import AnswerDecision, AnswerRequest, check_answers, decide
from applai.database import open_database
from applai.drafting import draft_application, drafted_fields
from applai.filling import FILLING_MODEL, by_code, plan_fill
from applai.models import AgentRun, Application, DraftAnswer, Offer, StateChange
from applai.profile import Profile, ProfileError, load_profile
from applai.scan import Watch

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
FORM = "https://jobs.lever.co/pivoine/1/apply"
CV_BYTES = b"%PDF-1.4 fictional CV of Jeanne Dupont"
WHY = "Pourquoi Pivoine Analytics ?"
ANSWER = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
LETTER = "Votre suivi des prêts m'intéresse (bibliothèques, réseaux). J'ai bâti une prévision."
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)  # the app's clock: its scans end then
PNG = base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"\0" * 16).decode()


def _field(label: str, kind: str, options: list[str] | None = None) -> dict[str, Any]:
    return {"label": label, "type": kind, "required": True, "options": options or []}


IDENTITY = [_field("Prénom", "text"), _field("Nom", "text"), _field("E-mail", "email"),
            _field("Téléphone", "phone"), _field("Ville", "text"),
            _field("CV", "file")]  # fmt: skip
QUESTION = _field(WHY, "textarea")  # field 6
LETTER_FILE = _field("Lettre de motivation", "file")  # field 7 after the question
CONTRACT = _field("Contrat souhaité", "select", ["CDI", "CDD", "Stage"])
REMOTE = _field("Télétravail", "radio", ["Oui", "Non"])
PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"},
        {"field": 5, "label": "CV", "kind": "attach", "value": "cv"}]  # fmt: skip


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    profile = profile_without_cv_sources()
    (tmp_path / "profile.yaml").write_text(f"{profile}\ncv: cv/jeanne-dupont.pdf\n")
    (tmp_path / "cv").mkdir()
    (tmp_path / "cv" / "jeanne-dupont.pdf").write_bytes(CV_BYTES)
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _client(data_dir: Path, *results: AgentResult) -> TestClient:
    runner = AgentRunner(FakeBackend(results))
    watch = Watch(http=httpx2.Client(), runner=runner, ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)
    return TestClient(app, base_url="http://127.0.0.1")


def _application(
    engine: Engine, fields: list[dict[str, Any]], state: str = "answers_checked",
    offer_values: dict[str, Any] | None = None, **more: Any,
) -> int:  # fmt: skip
    """A fictional Pivoine Analytics application whose answers the candidate checked: its id."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      company="Pivoine Analytics", state="accepted",
                      **{"title": "Data engineer", **(offer_values or {})})  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=FORM,
                                  form_fields=fields, **more)  # fmt: skip
        session.add(application)
        session.flush()
        run = AgentRun(user_id=1, offer_id=offer.id, application_id=application.id,
                       agent="drafting", model="claude-opus-5-5", started_at=datetime.now(UTC),
                       duration_ms=1, input_tokens=1, output_tokens=1, outcome="ok")  # fmt: skip
        session.add(run)
        session.flush()
        for index, field in enumerate(fields):
            letter = field is LETTER_FILE  # the letter was edited, the question accepted
            if field is QUESTION or letter:
                session.add(DraftAnswer(
                    user_id=1, application_id=application.id, agent_run_id=run.id,
                    kind="cover_letter" if letter else "question", field_index=index,
                    label=field["label"], sentences=[], text="Brouillon." if letter else ANSWER,
                    edited_text=LETTER if letter else None,
                    status="edited" if letter else "accepted",
                ))  # fmt: skip
        return application.id


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _choices(output: dict[str, list[str] | None]) -> AgentResult:
    usage = Usage(model=FILLING_MODEL, duration_ms=3000, input_tokens=2000, output_tokens=50)
    return AgentResult(output={"choices": output}, usage=usage)


def _planned(engine: Engine, application_id: int) -> dict[int, tuple[str, Any]]:
    """The stored fill plan: each field's kind of action and value."""
    plan = _get(engine, application_id).fill_plan or []
    return {action["field"]: (action["kind"], action["value"]) for action in plan}


def test_identity_and_checked_answers_are_planned_by_code_and_only_choices_ask_sonnet(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    plain = _application(engine, [*IDENTITY, QUESTION])
    ambiguous = _application(engine, [*IDENTITY, QUESTION, CONTRACT, REMOTE])
    no_run = FakeBackend([])
    sonnet = FakeBackend([_choices({"7": ["CDI"], "8": None})])  # 8: the facts do not settle it
    invented = FakeBackend([_choices({"7": ["Freelance"], "8": None})])  # not an option

    plan_fill(AgentRunner(no_run), engine, data_dir, plain, profile)
    plan_fill(AgentRunner(sonnet), engine, data_dir, ambiguous, profile)
    chosen = _planned(engine, ambiguous)
    with pytest.raises(AgentError, match="schema_mismatch"):
        plan_fill(AgentRunner(invented), engine, data_dir, ambiguous, profile)

    assert no_run.specs == []
    assert _planned(engine, plain) == {
        0: ("fill", "Jeanne"), 1: ("fill", "Dupont"), 2: ("fill", "jeanne.dupont@example.org"),
        3: ("fill", "+33 6 00 00 00 00"), 4: ("fill", "Lyon"), 5: ("attach", "cv"),
        6: ("fill", ANSWER),
    }  # fmt: skip
    [spec] = sonnet.specs
    assert "Contrat souhaité" in spec.input and WHY not in spec.input
    assert chosen[7] == ("choose", ["CDI"]) and 8 not in chosen
    assert _get(engine, ambiguous).fill_plan is None  # the invented choice dropped the old plan
    with Session(engine) as session:
        run, _ = session.scalars(select(AgentRun).where(AgentRun.agent == "filling"))
        offer_id = session.get_one(Application, ambiguous).offer_id
    assert (run.model, run.offer_id, run.application_id) == (FILLING_MODEL, offer_id, ambiguous)


SOUGHT = _field("Quel type de contrat recherches-tu ?", "radio", ["Stage", "Alternance",
                                                                   "CDI-CDD"])  # fmt: skip
HOW = _field("Comment avez-vous postulé ?", "select", ["LinkedIn", "JobTeaser", "Autre"])
INTERNSHIP = {"title": "Stage data engineer", "contract": "Stage", "source": "alert_jobteaser"}


def _targeting(profile: Profile, *contracts: str) -> Profile:
    return profile.model_copy(update={"targets": profile.targets.model_copy(
        update={"contracts": contracts})})  # fmt: skip


def _sent(backend: FakeBackend) -> list[dict[str, Any]]:
    """The offer each filling agent run was sent."""
    return [json.loads(spec.input)["offer"] for spec in backend.specs]


def test_the_offer_s_contract_and_source_settle_the_contract_sought_and_how_it_was_found(
    data_dir: Path, engine: Engine
):
    profile = _targeting(load_profile(data_dir), "internship", "apprenticeship")
    application_id = _application(engine, [*IDENTITY, SOUGHT, HOW], offer_values=INTERNSHIP)
    sonnet = FakeBackend([_choices({"6": ["Stage"], "7": ["JobTeaser"]})])

    plan_fill(AgentRunner(sonnet), engine, data_dir, application_id, profile)

    assert _sent(sonnet) == [{"contract_type": "internship", "source": "JobTeaser"}]
    assert "which contract the candidate seeks" in sonnet.specs[0].system_prompt
    planned = _planned(engine, application_id)
    assert (planned[6], planned[7]) == (("choose", ["Stage"]), ("choose", ["JobTeaser"]))


HEARD = [_field("How did you hear about us?", "text"),  # fields 6 and 7
         _field("Comment avez-vous connu cette offre ?", "textarea")]  # fmt: skip


def test_a_question_on_where_the_offer_was_found_is_not_drafted_and_filled_with_its_source(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, [*IDENTITY, *HEARD], offer_values=INTERNSHIP)
    no_run = FakeBackend([])

    plan_fill(AgentRunner(no_run), engine, data_dir, application_id, load_profile(data_dir))

    assert drafted_fields([*IDENTITY, *HEARD]) == ([], None)
    assert drafted_fields([*IDENTITY, QUESTION, *HEARD]) == ([6], None)
    assert no_run.specs == []
    planned = _planned(engine, application_id)
    assert (planned[6], planned[7]) == (("fill", "JobTeaser"), ("fill", "JobTeaser"))


def test_a_contract_not_among_the_targets_is_not_sent_and_an_unnamed_source_is_left_null(
    data_dir: Path, engine: Engine
):
    profile = _targeting(load_profile(data_dir), "internship", "apprenticeship")
    permanent = _application(engine, [*IDENTITY, SOUGHT, HOW], offer_values={
        "title": "Data engineer", "contract": "CDI", "source": "alert_hellowork"})  # fmt: skip
    via_board = _application(engine, [*IDENTITY, SOUGHT, HOW], offer_values={
        **INTERNSHIP, "source": "alert_google", "board": "Indeed"})  # fmt: skip
    google = _application(engine, [*IDENTITY, HOW], offer_values={
        **INTERNSHIP, "source": "alert_google"})  # fmt: skip
    by_hand = _application(engine, [*IDENTITY, HOW], offer_values={
        **INTERNSHIP, "source": None})  # fmt: skip
    sonnet = FakeBackend([_choices({"6": None, "7": None}), _choices({"6": ["Stage"], "7": None}),
                          _choices({"6": None}), _choices({"6": None})])  # fmt: skip

    for application_id in (permanent, via_board, google, by_hand):
        plan_fill(AgentRunner(sonnet), engine, data_dir, application_id, profile)

    assert _sent(sonnet) == [{"source": "HelloWork"},
                             {"contract_type": "internship", "source": "Indeed"},
                             {"contract_type": "internship", "source": "Google"},
                             {"contract_type": "internship"}]  # fmt: skip
    assert "null when no option names it" in sonnet.specs[0].system_prompt
    assert _planned(engine, permanent).keys() == set(range(6))  # both left empty
    assert _planned(engine, via_board)[6] == ("choose", ["Stage"])
    assert 7 not in _planned(engine, via_board)
    assert 6 not in _planned(engine, google) and 6 not in _planned(engine, by_hand)


def test_a_drafted_letter_is_planned_for_its_textarea_with_its_blank_lines(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    application_id = _application(engine, [_field("Lettre de motivation", "textarea")],
                                  state="form_captured")  # fmt: skip
    paragraphs = [[{"text": LETTER, "facts": ["F1"]}], [{"text": ANSWER, "facts": ["F3"]}],
                  [{"text": "Je serais heureuse d'en parler.", "facts": ["F1"]}]]  # fmt: skip
    judged = AgentResult(output={"verdicts": [{"supported": True, "reason": None}] * 3},
                         usage=Usage(model="claude-haiku-5-5"))  # fmt: skip
    drafted = AgentResult(output={"answers": {}, "cover_letter": paragraphs},
                          usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    draft_application(AgentRunner(FakeBackend([drafted, judged])), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))
        decide(session, 1, application_id, answer.id, AnswerRequest(decision=AnswerDecision.ACCEPT))
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    body = f"{LETTER}\n\n{ANSWER}\n\nJe serais heureuse d'en parler."
    assert _planned(engine, application_id) == {
        0: ("fill", f"Madame, Monsieur,\n\n{body}\n\nCordialement,\nJeanne Dupont"),
    }


def test_a_letter_asked_as_a_textarea_and_as_a_file_is_attached_and_the_textarea_left_unfilled(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    fields = [_field("Lettre de motivation", "textarea"), _field("Lettre de motivation", "file")]
    application_id = _application(engine, fields, state="form_captured")
    paragraphs = [[{"text": LETTER, "facts": ["F1"]}]] * 3
    judged = AgentResult(output={"verdicts": [{"supported": True, "reason": None}] * 3},
                         usage=Usage(model="claude-haiku-5-5"))  # fmt: skip
    drafted = AgentResult(output={"answers": {}, "cover_letter": paragraphs},
                          usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    draft_application(AgentRunner(FakeBackend([drafted, judged])), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))
        decide(session, 1, application_id, answer.id, AnswerRequest(decision=AnswerDecision.ACCEPT))
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert _planned(engine, application_id) == {1: ("attach", "cover_letter")}


def test_an_optional_field_the_facts_cannot_answer_is_left_blank_and_nothing_blocks_the_fill(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    address = {**_field("Adresse", "textarea"), "required": False}
    application_id = _application(engine, [*IDENTITY, address], state="form_captured")
    drafted = AgentResult(output={"answers": {"6": {"missing": "Les faits n'ont pas d'adresse."}}},
                          usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    draft_application(AgentRunner(FakeBackend([drafted])), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))
        assert answer.status == "cleared"
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert 6 not in _planned(engine, application_id)
    assert _get(engine, application_id).state == "answers_checked"


def test_a_name_field_drafting_leaves_to_identity_is_filled_with_the_name(
    data_dir: Path, engine: Engine
):
    # Drafting skips any text field naming a name; Filling fills it, never leaves it blank.
    profile = load_profile(data_dir)
    alone = _application(engine, [_field("Votre nom", "text")])
    with_first = _application(engine, [_field("Prénom", "text"), _field("Votre nom", "text")])

    for application_id in (alone, with_first):
        plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert _planned(engine, alone) == {0: ("fill", "Jeanne Dupont")}
    assert _planned(engine, with_first) == {0: ("fill", "Jeanne"), 1: ("fill", "Dupont")}


def _by_code(data_dir: Path, *labels: str) -> dict[int, str | list[str]]:
    fields = [_field(label, "text") for label in labels]
    actions, _ = by_code(fields, {}, load_profile(data_dir), cv=False)
    return {action.field: action.value for action in actions}


def test_a_field_asking_both_names_gets_the_full_name(data_dir: Path):
    # "Nom et prénom" holds "prénom", yet is no first-name field.
    labels = ("Nom et prénom", "Prénom et nom", "Nom complet")

    for label in labels:
        assert _by_code(data_dir, label) == {0: "Jeanne Dupont"}
    assert _by_code(data_dir, *labels) == dict.fromkeys(range(3), "Jeanne Dupont")


def test_a_first_name_field_still_gets_the_first_name_and_a_name_beside_it_the_last(
    data_dir: Path,
):
    assert _by_code(data_dir, "Prénom") == {0: "Jeanne"}
    assert _by_code(data_dir, "Prénom", "Nom") == {0: "Jeanne", 1: "Dupont"}


def test_a_label_that_is_not_the_candidates_own_name_or_phone_is_left_empty(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    fields = [_field("Nom de l'école", "text"), _field("Company name", "text"),
              _field("Êtes-vous mobile ?", "text"), _field("Nom complet *", "text"),
              _field("Numéro de mobile", "text")]  # fmt: skip
    application_id = _application(engine, fields)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert _planned(engine, application_id) == {
        3: ("fill", "Jeanne Dupont"),
        4: ("fill", profile.identity.phone),
    }


def test_a_month_field_is_left_empty_for_the_candidate(data_dir: Path, engine: Engine):
    profile = load_profile(data_dir)
    application_id = _application(engine, [_field("Prénom", "text"), _field("De", "month")])
    no_run = FakeBackend([])

    plan_fill(AgentRunner(no_run), engine, data_dir, application_id, profile)

    assert _planned(engine, application_id) == {0: ("fill", "Jeanne")}
    assert no_run.specs == []


def test_a_failed_replan_drops_the_old_plan_so_the_extension_is_not_offered_it(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    application_id = _application(engine, [*IDENTITY, CONTRACT], fill_plan=PLAN)
    invented = _choices({"6": ["Freelance"]})

    with pytest.raises(AgentError):
        plan_fill(AgentRunner(FakeBackend([invented])), engine, data_dir, application_id, profile)

    failed = _get(engine, application_id)
    assert (failed.fill_plan, failed.fill_error) == (None, "agent filling failed: schema_mismatch")


def _pdf_text(pdf: bytes) -> str:
    """The text a PDF shows, its lines joined by one space."""
    pages = PdfReader(io.BytesIO(pdf)).pages
    return " ".join(" ".join(page.extract_text().split()) for page in pages)


def test_a_cover_letter_file_field_gets_a_pdf_of_the_checked_letter_served_to_the_extension(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, [*IDENTITY, QUESTION, LETTER_FILE], state="drafted")

    with _client(data_dir) as client:
        checked = client.post(f"/api/applications/{application_id}/answers-checked")
        letter = client.get(f"/api/browser/fills/{application_id}/files/cover_letter")
        cv = client.get(f"/api/browser/fills/{application_id}/files/cv")

    assert checked.status_code == 204
    assert _planned(engine, application_id)[7] == ("attach", "cover_letter")
    assert letter.status_code == 200 and letter.headers["content-type"] == "application/pdf"
    assert letter.content.startswith(b"%PDF-") and LETTER in _pdf_text(letter.content)
    assert (data_dir / "applications" / str(application_id) / "cover_letter.pdf").is_file()
    assert (cv.status_code, cv.content) == (200, CV_BYTES)


def test_a_fill_serves_each_captured_field_s_section_for_the_blocks_it_adds(
    data_dir: Path, engine: Engine
):
    work = "Expérience professionnelle"
    block = [{**_field("Intitulé du poste", "text"), "section": work},
             {**_field("Entreprise", "text"), "section": work}]  # fmt: skip
    _application(engine, [*IDENTITY, *block], fill_plan=PLAN)

    with _client(data_dir) as client:
        listed = client.get("/api/browser/fills", headers=EXTENSION).json()

    assert [(fill["labels"][-2:], fill["sections"]) for fill in listed] == [
        (["Intitulé du poste", "Entreprise"], [None] * len(IDENTITY) + [work, work])
    ]


def test_waiting_fills_are_listed_and_the_filled_form_moves_the_application_to_filled(
    data_dir: Path, engine: Engine
):
    waiting = _application(engine, IDENTITY, fill_plan=PLAN)
    _application(engine, IDENTITY)  # no plan yet
    _application(engine, IDENTITY, state="drafted", fill_plan=PLAN)
    _application(engine, IDENTITY, fill_plan=PLAN, fill_failed_at=datetime(2026, 11, 24))
    fields = [{"field": 0, "value": "Jeanne"}, {"field": 5, "file": "cv.pdf"},
              {"field": 1, "unfilled": "no value planned"}]  # fmt: skip
    filled = {"fields": fields, "screenshot": PNG}

    with _client(data_dir) as client:
        listed = client.get("/api/browser/fills", headers=EXTENSION)
        sent = client.post(f"/api/browser/fills/{waiting}", json=filled, headers=EXTENSION)

    labels = [field["label"] for field in IDENTITY]  # as captured: the blocks to add
    assert listed.json() == [{"application_id": waiting, "url": FORM, "actions": PLAN,
                              "labels": labels, "sections": [None] * len(labels)}]  # fmt: skip
    assert sent.status_code == 204
    application = _get(engine, waiting)
    assert application.state == "filled"
    assert application.filled_fields == [
        {"field": 0, "value": "Jeanne", "file": None, "unfilled": None},
        {"field": 5, "value": None, "file": "cv.pdf", "unfilled": None},
        {"field": 1, "value": None, "file": None, "unfilled": "no value planned"},
    ]
    png = data_dir / "applications" / str(waiting) / "filled.png"
    assert png.read_bytes() == base64.b64decode(PNG)
    with Session(engine) as session:
        change = session.scalars(select(StateChange).order_by(StateChange.id.desc())).first()
    assert change is not None and (change.from_state, change.to_state, change.actor) == (
        "answers_checked", "filled", "filling",
    )  # fmt: skip


def test_a_fill_posted_without_a_screenshot_is_refused_shown_and_a_retry_fills_once(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, IDENTITY, fill_plan=PLAN)
    path = f"/api/browser/fills/{application_id}"
    fields = [{"field": 0, "value": "Jeanne"}]

    with _client(data_dir) as client:
        refused = client.post(path, json={"fields": fields}, headers=EXTENSION)
        listed = client.get("/api/browser/fills", headers=EXTENSION).json()
        [row] = [r for r in client.get("/api/applications").json()["in_progress"]
                 if r["id"] == application_id]  # fmt: skip
        retried = client.post(f"/api/applications/{application_id}/fill")
        filled = client.post(path, json={"fields": fields, "screenshot": PNG}, headers=EXTENSION)
        again = client.post(path, json={"fields": fields, "screenshot": PNG}, headers=EXTENSION)

    assert (refused.status_code, listed) == (422, [])  # waits for the next scan
    assert (row["state"], row["fill_error"]) == ("answers_checked", "fill_no_screenshot")
    assert (retried.status_code, filled.status_code, again.status_code) == (202, 204, 409)
    application = _get(engine, application_id)
    assert (application.state, application.fill_error) == ("filled", None)
    with Session(engine) as session:
        changes = session.scalars(select(StateChange).where(
            StateChange.application_id == application_id)).all()  # fmt: skip
    assert [(c.from_state, c.to_state) for c in changes] == [("answers_checked", "filled")]


@pytest.mark.parametrize(
    ("reason", "says"),
    [("not_filled", "aucun champ"), ("no_screenshot", "son onglet reste ouvert")],
)  # fmt: skip
def test_a_fill_that_entered_nothing_and_one_not_photographed_each_show_their_own_message(
    data_dir: Path, engine: Engine, reason: str, says: str
):
    application_id = _application(engine, IDENTITY, fill_plan=PLAN)
    fr = json.loads((Path(__file__).parents[1] / "frontend/src/locales/fr.json").read_text("utf8"))

    with _client(data_dir) as client:
        failed = client.post(f"/api/browser/fills/{application_id}/failure",
                             json={"reason": reason}, headers=EXTENSION)  # fmt: skip
        waiting = client.get("/api/browser/fills", headers=EXTENSION).json()
        [row] = [r for r in client.get("/api/applications").json()["in_progress"]
                 if r["id"] == application_id]  # fmt: skip

    assert (failed.status_code, waiting) == (204, [])  # not filled again before the next scan
    assert (row["state"], row["fill_error"]) == ("answers_checked", f"fill_{reason}")
    assert says in fr[f"message.{row['fill_error']}"]
    other = "no_screenshot" if reason == "not_filled" else "not_filled"
    assert fr[f"message.fill_{reason}"] != fr[f"message.fill_{other}"]


@pytest.mark.parametrize(
    "origin", ["https://evil.example", "chrome-extension://" + "a" * 32, "http://127.0.0.1"],
    ids=["another-site", "another-extension", "the-app-itself"],
)  # fmt: skip
def test_fill_routes_refuse_another_origin_and_applications_not_waiting(
    data_dir: Path, engine: Engine, origin: str
):
    waiting = _application(engine, IDENTITY, fill_plan=PLAN)
    drafted = _application(engine, IDENTITY, state="drafted", fill_plan=PLAN)
    filled: dict[str, Any] = {"fields": []}
    failed, foreign = {"reason": "not_loaded"}, {"Origin": origin}

    with _client(data_dir) as client:
        refused = [
            client.get("/api/browser/fills", headers=foreign),
            client.get(f"/api/browser/fills/{waiting}/files/cv", headers=foreign),
            client.post(f"/api/browser/fills/{waiting}", json=filled, headers=foreign),
            client.post(f"/api/browser/fills/{waiting}/failure", json=failed, headers=foreign),
        ]
        not_waiting = [
            client.get(f"/api/browser/fills/{drafted}/files/cv"),
            client.get(f"/api/browser/fills/{waiting}/files/cover_letter"),  # not in its plan
            client.post(f"/api/browser/fills/{drafted}", json=filled, headers=EXTENSION),
            client.post(f"/api/browser/fills/{drafted}/failure", json=failed, headers=EXTENSION),
        ]

    assert [response.status_code for response in refused] == [403] * 4
    assert [response.status_code for response in not_waiting] == [409, 404, 409, 409]
    application = _get(engine, waiting)
    assert (application.state, application.fill_error) == ("answers_checked", None)
    assert _get(engine, drafted).state == "drafted"


@pytest.mark.parametrize("cv", ["../outside.pdf", "/etc/hostname", "link/outside.pdf"])
def test_the_profile_refuses_a_cv_outside_the_data_directory(tmp_path: Path, cv: str):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (tmp_path / "outside.pdf").write_bytes(CV_BYTES)
    (data_dir / "link").symlink_to(tmp_path)
    write_profile_without_cv_sources(data_dir)
    with (data_dir / "profile.yaml").open("a") as profile:
        profile.write(f"\ncv: {cv}\n")

    with pytest.raises(ProfileError, match="cv") as refused:
        load_profile(data_dir)

    assert cv not in str(refused.value)


def test_a_failed_fill_is_kept_on_the_application_and_shown_on_the_dashboard(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, IDENTITY, fill_plan=PLAN)

    with _client(data_dir) as client:
        failed = client.post(f"/api/browser/fills/{application_id}/failure",
                             json={"reason": "not_loaded"}, headers=EXTENSION)  # fmt: skip
        listed = client.get("/api/browser/fills", headers=EXTENSION)
        board = client.get("/api/applications").json()

    assert (failed.status_code, listed.json()) == (204, [])
    assert _get(engine, application_id).state == "answers_checked"
    [row] = [row for row in board["in_progress"] if row["id"] == application_id]
    assert row["fill_error"] == "fill_not_loaded"


def test_a_sign_in_page_is_kept_as_the_fill_error_and_the_retry_asks_the_extension_at_once(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, IDENTITY, fill_plan=PLAN)
    path = f"/api/browser/fills/{application_id}"

    with _client(data_dir) as client:
        failed = client.post(f"{path}/failure", json={"reason": "sign_in_needed"},
                             headers=EXTENSION)  # fmt: skip
        listed = client.get("/api/browser/fills", headers=EXTENSION).json()
        [row] = [r for r in client.get("/api/applications").json()["in_progress"]
                 if r["id"] == application_id]  # fmt: skip
        retried = client.post(f"/api/applications/{application_id}/fill")  # signed in
        again = client.get("/api/browser/fills", headers=EXTENSION).json()

    assert (failed.status_code, row["fill_error"]) == (204, "fill_sign_in_needed")
    assert listed == []  # the minute's round opens no tab: a closed tab is not opened again
    assert row["state"] == "answers_checked"
    assert retried.status_code == 202
    [fill] = again  # once, planned again by code: nothing filled or sent meanwhile
    assert (fill["application_id"], fill["url"]) == (application_id, FORM)
    application = _get(engine, application_id)
    assert (application.state, application.fill_error, application.filled_fields) == (
        "answers_checked", None, None,
    )  # fmt: skip


def test_the_extension_resumes_a_signed_in_fill_once_and_a_second_resume_changes_nothing(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, IDENTITY, fill_plan=PLAN)
    path = f"/api/browser/fills/{application_id}"
    signed_in = f"/api/browser/signed-in/{application_id}"
    filled = {"fields": [{"field": 0, "value": "Jeanne"}], "screenshot": PNG}

    with _client(data_dir) as client:
        client.post(f"{path}/failure", json={"reason": "sign_in_needed"}, headers=EXTENSION)
        foreign = client.post(signed_in, headers={"Origin": "https://evil.example"})
        resumed = client.post(signed_in, headers=EXTENSION)  # the kept tab shows no sign-in page
        listed = client.get("/api/browser/fills", headers=EXTENSION).json()
        sent = client.post(path, json=filled, headers=EXTENSION)
        resumed_again = client.post(signed_in, headers=EXTENSION)  # the tab loads once more
        listed_again = client.get("/api/browser/fills", headers=EXTENSION).json()
        sent_again = client.post(path, json=filled, headers=EXTENSION)
        missing = client.post("/api/browser/signed-in/999", headers=EXTENSION)

    assert foreign.status_code == 403
    assert (resumed.status_code, [f["application_id"] for f in listed]) == (204, [application_id])
    assert sent.status_code == 204
    assert (resumed_again.status_code, listed_again, sent_again.status_code) == (204, [], 409)
    assert missing.status_code == 404
    application = _get(engine, application_id)
    assert (application.state, application.fill_error) == ("filled", None)
    with Session(engine) as session:
        changes = session.scalars(select(StateChange).where(
            StateChange.application_id == application_id)).all()  # fmt: skip
    assert [(c.from_state, c.to_state) for c in changes] == [("answers_checked", "filled")]


def test_a_signed_in_report_does_not_resume_a_fill_that_failed_for_another_reason(
    data_dir: Path, engine: Engine
):
    application_id = _application(engine, IDENTITY, fill_plan=PLAN)

    with _client(data_dir) as client:
        client.post(f"/api/browser/fills/{application_id}/failure", json={"reason": "not_loaded"},
                    headers=EXTENSION)  # fmt: skip
        resumed = client.post(f"/api/browser/signed-in/{application_id}", headers=EXTENSION)
        listed = client.get("/api/browser/fills", headers=EXTENSION).json()

    assert (resumed.status_code, listed) == (204, [])  # it waits for the next scan
    assert _get(engine, application_id).fill_error == "fill_not_loaded"


def test_a_failed_plan_is_kept_and_retried_by_hand(data_dir: Path, engine: Engine):
    application_id = _application(engine, [*IDENTITY, CONTRACT], state="drafted")
    invented, chosen = _choices({"6": ["Freelance"]}), _choices({"6": ["CDI"]})

    with _client(data_dir, invented, chosen) as client:
        client.post(f"/api/applications/{application_id}/answers-checked")
        failed = _get(engine, application_id)
        retried = client.post(f"/api/applications/{application_id}/fill")

    assert (failed.fill_plan, failed.fill_error) == (
        None, "agent filling failed: schema_mismatch",
    )  # fmt: skip
    assert retried.status_code == 202
    assert _get(engine, application_id).fill_error is None
    assert _planned(engine, application_id)[6] == ("choose", ["CDI"])
