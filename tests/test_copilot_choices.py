"""Copilot's choices (ADR 0014): the language and the photo the candidate chose in the extension
decide the CV, the letter and the answers; the extension's window asks applAI what it detects
before the click and which files will be sent after it. In the real app on a real database; the
models are mocked."""

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from demo_profile import profile_without_cv_sources
from fastapi.testclient import TestClient
from letters import padded
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session
from test_copilot import NO_COMPANY, POSTING, _copilot  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_cv_tailoring import _tailored  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_filling import EXTENSION_ID, FORM, IDENTITY, _client  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_filling_cv import (  # type: ignore[import-not-found]
    FRENCH,
    _headline,  # pyright: ignore[reportPrivateUsage]
    _sources,  # pyright: ignore[reportPrivateUsage]
    _text,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.models import AgentRun, Application, DraftAnswer, Label, Offer
from applai.pipeline.cv_tailoring import tailor_in_background
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile
from applai.texts.cv_tailoring import AGENT as CV_TAILORING
from applai.texts.drafting import DRAFTING_MODEL, SYSTEM_PROMPT

URL = "https://jobs.lever.co/brightlake/4f2a-data-engineer"
NOON = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
WHY: dict[str, Any] = {
    "label": "Pourquoi Brightlake ?", "type": "textarea", "required": True, "options": [],
}  # fmt: skip
LETTER: dict[str, Any] = {
    "label": "Lettre de motivation", "type": "file", "required": False, "options": []}  # fmt: skip
FIELDS = [*IDENTITY, WHY, LETTER]  # the question is field 6, the letter field 7
SENTENCE = {"text": "I built delivery time forecasting for 120 warehouses.", "facts": ["F3"]}
LETTER_SENTENCE = {"text": "Brightlake's library loans interest me.", "facts": ["F3"]}
DRAFTED = AgentResult(
    output={
        "answers": {"6": [SENTENCE]},
        "formal": False,
        "cover_letter": padded([[LETTER_SENTENCE]] * 3),
    },
    usage=Usage(model=DRAFTING_MODEL, duration_ms=9000, input_tokens=4000, output_tokens=600),
)
JUDGE_DOWN = AgentError("drafting_judge", FailureKind.TIMEOUT)  # never blocks
CHOSEN = "Choisi dans l'extension"
ENGLISH = "We are looking for a data engineer to build the pipelines of our team, with you."


def _page(text: str) -> str:
    """The page of the fictional Brightlake's offer, its description text."""
    company = {"@type": "Organization", "name": "Brightlake"}
    posting = POSTING | {"description": f"<p>{text}</p>", "hiringOrganization": company}
    return (f'<html><head><script type="application/ld+json">{json.dumps(posting)}</script>'
            f"</head><body><main><p>{text}</p></main></body></html>")  # fmt: skip


PAGE, ENGLISH_PAGE = _page(FRENCH), _page(ENGLISH)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The demo profile with its French and English CV sources and a photo rule."""
    rule = "cv_photo_rule: Une photo pour les entreprises françaises, sinon aucune.\n"
    (tmp_path / "profile.yaml").write_text(f"{profile_without_cv_sources()}\n{rule}")
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    _sources(tmp_path, "fr", "en")
    return tmp_path


def _application(
    engine: Engine, fields: list[dict[str, Any]], language: str | None, photo: str | None = "auto",
    url: str = URL, state: str = "form_captured", title: str = "Data engineer",
) -> int:  # fmt: skip
    """A form_captured application to the fictional Brightlake, whose offer is in French,
    taken by copilot with these choices (none: never taken by copilot)."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, title=title, company="Brightlake",
                      state="accepted", description=FRENCH, contract="CDI")  # fmt: skip
        session.add(offer)
        session.flush()
        copilot = {} if language is None else {
            "copilot_at": NOON, "copilot_tab_id": 812, "copilot_language": language,
            "copilot_photo": photo}  # fmt: skip
        application = Application(user_id=1, offer_id=offer.id, state=state,
                                  form_url=FORM, form_fields=fields, **copilot)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _draft(engine: Engine, data_dir: Path, application_id: int, *results: Any) -> FakeBackend:
    backend = FakeBackend(results)
    profile = load_profile(data_dir)
    draft_application(AgentRunner(backend), engine, application_id, profile, data_dir)
    return backend


def _tailor(engine: Engine, data_dir: Path, application_id: int, result: Any) -> None:
    """Copilot's CV tailoring, as the click starts it (applai.pipeline.cv_tailoring)."""
    runner = AgentRunner(FakeBackend([result]))
    lock = runner.lock(CV_TAILORING, application_id=application_id)
    tailor_in_background(engine, data_dir, runner, application_id, lock)


def _check_answers(engine: Engine, client: TestClient, application_id: int) -> None:
    """Copilot passed the answers gate on its own when drafted (pass_answers_gate): the fill is
    planned."""
    application = _get(engine, application_id)
    assert (application.state, application.fill_error) == ("answers_checked", None)


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def _answers(engine: Engine) -> dict[int, str]:
    with Session(engine) as session:
        return {a.field_index: a.text for a in session.scalars(select(DraftAnswer))}


def _count(engine: Engine, model: type[Offer] | type[Application] | type[Label]) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(model)) or 0


def _status(client: TestClient, url: str = URL) -> Any:
    return client.get("/api/browser/copilot", params={"url": url})


def test_english_chosen_gives_the_english_cv_letter_and_answers_on_a_french_offer(
    engine: Engine, data_dir: Path
):
    application_id = _application(engine, FIELDS, "en")

    _tailor(engine, data_dir, application_id, _tailored())
    _draft(engine, data_dir, application_id, DRAFTED, JUDGE_DOWN)
    answers = _answers(engine)
    with _client(data_dir) as client:
        _check_answers(engine, client, application_id)
        cv = client.get(f"/api/applications/{application_id}/files/cv")
        letter = client.get(f"/api/applications/{application_id}/files/cover_letter")

    assert answers[7].startswith("Dear Hiring Team,\n\n")
    assert answers[7].endswith("Kind regards,\nJeanne Dupont")
    assert (cv.status_code, letter.status_code) == (200, 200)
    assert "CV_Jeanne_Dupont.pdf" in cv.headers["content-disposition"]
    assert "Cover_letter_Jeanne_Dupont.pdf" in letter.headers["content-disposition"]
    text = " ".join(_text(cv.content).split())
    assert "Analytics engineer" in text and "Data engineer for six years" in text  # tailored, en
    assert "Subject:" in _text(letter.content)
    assert re.search(r"Lyon, \d+ [A-Z][a-z]+ \d{4}", _text(letter.content))  # an English date


def test_drafting_receives_the_chosen_language_and_its_prompt_lets_it_win(
    engine: Engine, data_dir: Path
):
    chosen = _application(engine, [*IDENTITY, WHY], "en")
    backend = _draft(engine, data_dir, chosen, _result_for(6), JUDGE_DOWN, _tailored())
    other = _application(engine, [*IDENTITY, WHY], None, url=f"{URL}-analyst")
    unchosen = _draft(engine, data_dir, other, _result_for(6), JUDGE_DOWN, _tailored())

    [drafting] = [spec for spec in backend.specs if spec.name == "drafting"]
    [plain] = [spec for spec in unchosen.specs if spec.name == "drafting"]
    assert json.loads(drafting.input)["language"] == "en"
    prompt = " ".join(drafting.system_prompt.split())
    assert "whatever the language of the question" in prompt
    assert "language" not in json.loads(plain.input)  # the bench's input, as before
    assert plain.system_prompt == SYSTEM_PROMPT


def _result_for(field: int) -> AgentResult:
    return DRAFTED.model_copy(update={"output": {"answers": {str(field): [SENTENCE]}}})


@pytest.mark.parametrize(
    ("chosen", "rule", "photo", "reason"),
    [
        ("with", "without", "with", CHOSEN),
        ("without", "with", "without", CHOSEN),
        ("auto", "with", "with", "La règle du profil."),
    ],
)
def test_a_photo_chosen_in_the_extension_wins_over_the_profiles_rule_and_auto_keeps_it(
    engine: Engine, data_dir: Path, chosen: str, rule: str, photo: str, reason: str
):
    application_id = _application(engine, IDENTITY, "fr", chosen)

    _tailor(engine, data_dir, application_id, _tailored(photo=rule))
    _draft(engine, data_dir, application_id)

    application = _get(engine, application_id)
    assert (application.state, application.cv_photo, application.cv_photo_reason) == (
        "answers_checked", photo, reason)  # fmt: skip


@pytest.mark.parametrize(("html", "language"), [(PAGE, "fr"), (ENGLISH_PAGE, "en")])
def test_the_preview_answers_the_pages_language_and_the_cv_languages_and_creates_nothing(
    engine: Engine, data_dir: Path, html: str, language: str
):
    with _client(data_dir) as client:
        preview = client.post("/api/browser/copilot/preview", json={"url": URL, "html": html})

    assert preview.status_code == 200
    assert preview.json() == {
        "offer_id": None, "application_id": None, "state": None, "offer_language": language,
        "cv_languages": ["fr", "en"], "refusal": None, "title": "Data engineer",
        "company": "Brightlake", "location": None, "contract": None,
        "work_mode": None}  # fmt: skip
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [0, 0, 0]


def test_the_preview_of_a_known_offer_gives_its_own_title_company_and_tags(
    engine: Engine, data_dir: Path
):
    _application(engine, IDENTITY, None, state="created")
    with Session(engine) as session, session.begin():
        offer = session.scalars(select(Offer)).one()
        offer.location, offer.work_mode = "Lyon", "hybrid"

    with _client(data_dir) as client:
        preview = client.post("/api/browser/copilot/preview", json={"url": URL, "html": PAGE})

    card = ("title", "company", "location", "work_mode", "contract")
    assert {k: preview.json()[k] for k in card} == {
        "title": "Data engineer", "company": "Brightlake", "location": "Lyon",
        "work_mode": "hybrid", "contract": "CDI"}  # fmt: skip


@pytest.mark.parametrize(
    ("state", "values", "failed"),
    [
        ("created", {}, None),
        ("created", {"form_agent_error": "timeout"}, "read"),
        ("form_captured", {"draft_error": "no profile"}, "draft"),
        ("answers_checked", {"fill_error": "timeout"}, "fill"),
    ],
)
def test_the_status_gives_the_choices_made_and_the_step_that_failed(
    engine: Engine, data_dir: Path, state: str, values: dict[str, Any], failed: str | None
):
    application_id = _application(engine, IDENTITY, "en", "without", state=state)
    with Session(engine) as session, session.begin():
        for name, value in values.items():
            setattr(session.get_one(Application, application_id), name, value)

    with _client(data_dir) as client:
        status = _status(client).json()

    assert (status["language"], status["photo"], status["failed"]) == ("en", "without", failed)


def test_the_status_of_an_application_copilot_never_took_has_no_choices(
    engine: Engine, data_dir: Path
):
    _application(engine, IDENTITY, None, state="created")

    with _client(data_dir) as client:
        status = _status(client).json()

    assert (status["language"], status["photo"], status["failed"]) == (None, None, None)


@pytest.mark.parametrize(
    ("earlier", "url", "html", "status", "detail"),
    [
        ("sent", URL, PAGE, 409, "duplicate"),
        ("dropped", URL, PAGE, 409, "Candidature abandonnée le"),
        ("validated", f"{URL}-analyst", PAGE, 409, "used"),  # Brightlake's one place is taken
        (None, None, NO_COMPANY, 404, "ni offre ni entreprise"),
    ],
)  # fmt: skip
def test_the_preview_answers_each_refusal_of_the_click_and_creates_nothing(
    engine: Engine, data_dir: Path, earlier: str | None, url: str | None, html: str, status: int,
    detail: str,
):  # fmt: skip
    (data_dir / "company_limits.yaml").write_text("- company: Brightlake\n  max: 1\n  days: 90\n")
    if earlier is not None and url is not None:  # another URL: another offer, another title
        job = "Data engineer" if url == URL else "Data analyst"
        _application(engine, IDENTITY, None, url=url, state=earlier, title=job)
    before = [_count(engine, model) for model in (Offer, Application, Label)]

    with _client(data_dir) as client:
        preview = client.post("/api/browser/copilot/preview", json={"url": URL, "html": html})
        click = _copilot(client, url=URL, html=html)

    assert preview.status_code == 200
    assert preview.json()["refusal"] == {"status": status, "detail": click.json()["detail"]}
    assert click.status_code == status
    assert detail in json.dumps(click.json()["detail"], ensure_ascii=False)
    assert [_count(engine, model) for model in (Offer, Application, Label)] == before


def test_a_language_with_no_cv_source_is_refused_by_the_click_in_french(
    engine: Engine, data_dir: Path
):
    (data_dir / "profile.yaml").write_text(profile_without_cv_sources())
    _sources(data_dir, "fr")

    with _client(data_dir) as client:
        preview = client.post("/api/browser/copilot/preview", json={"url": URL, "html": PAGE})
        refused = _copilot(client, url=URL, language="en")

    assert preview.json()["cv_languages"] == ["fr"]
    assert (refused.status_code, refused.json()["detail"]) == (
        422, "Pas de CV en anglais dans le profil.")  # fmt: skip
    assert [_count(engine, model) for model in (Offer, Application, Label)] == [0, 0, 0]


def test_a_click_keeps_the_letters_language_on_a_taken_over_application_with_one_cv_source(
    engine: Engine, data_dir: Path
):
    (data_dir / "profile.yaml").write_text(profile_without_cv_sources())
    _sources(data_dir, "fr")
    application_id = _application(engine, FIELDS, None, state="drafted")
    with Session(engine) as session, session.begin():  # its letter was drafted in English
        session.get_one(Offer, _get(engine, application_id).offer_id).description = ENGLISH

    with _client(data_dir) as client:
        french = _copilot(client, url=URL, html=PAGE, language="fr")
        english = _copilot(client, url=URL, html=PAGE, language="en")

    assert (french.status_code, english.status_code) == (409, 422)
    assert "en anglais" in french.json()["detail"]
    assert _get(engine, application_id).copilot_language is None


def test_the_status_lists_no_file_before_tailoring_then_each_attached_file_and_its_url(
    engine: Engine, data_dir: Path
):
    application_id = _application(engine, FIELDS, "en")

    with _client(data_dir) as client:
        unknown = _status(client, "https://jobs.lever.co/brightlake/99-analyst")
        before = _status(client).json()
    _tailor(engine, data_dir, application_id, _tailored())
    _draft(engine, data_dir, application_id, DRAFTED, JUDGE_DOWN)
    with _client(data_dir) as client:
        _check_answers(engine, client, application_id)
        after = _status(client).json()
        served = [client.get(file["url"]) for file in after["files"]]

    assert unknown.status_code == 404
    assert (before["application_id"], before["state"], before["files"]) == (
        application_id, "form_captured", [])  # fmt: skip
    assert after["state"] == "answers_checked"
    assert [(f["slot"], f["name"], f["warning"]) for f in after["files"]] == [
        ("cv", "CV_Jeanne_Dupont.pdf", None),
        ("cover_letter", "Cover_letter_Jeanne_Dupont.pdf", None),
    ]  # fmt: skip
    assert [(r.status_code, r.content[:4]) for r in served] == [(200, b"%PDF")] * 2


def test_a_failed_tailoring_is_traced_and_the_status_says_the_untailored_cv_is_attached(
    engine: Engine, data_dir: Path
):
    application_id = _application(engine, IDENTITY, "en", "with")
    failed = AgentError(CV_TAILORING, FailureKind.TIMEOUT)

    _tailor(engine, data_dir, application_id, failed)
    _draft(engine, data_dir, application_id)
    with _client(data_dir) as client:
        _check_answers(engine, client, application_id)
        first = _status(client).json()
        again = _status(client).json()
        cv = client.get(first["files"][0]["url"])

    with Session(engine) as session:
        run = session.scalars(select(AgentRun).where(AgentRun.agent == CV_TAILORING)).one()
    assert run.outcome != "ok"  # in the application's trace, as today
    application = _get(engine, application_id)
    assert (application.state, application.cv_photo) == ("answers_checked", None)
    assert [(f["slot"], f["warning"]) for f in first["files"]] == [("cv", "cv_untailored")]
    assert again == first  # asking again changes nothing, and nothing is sent
    assert _headline("en", "permanent") in _text(cv.content)  # still the English one
