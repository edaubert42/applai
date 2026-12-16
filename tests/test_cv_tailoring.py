"""CV tailoring: an agent adapts a copy of the chosen CV to the offer, code checks each change."""

import io
import json
import re
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from demo_profile import profile_without_cv_sources
from pypdf import PdfReader
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_filling import (  # type: ignore[import-not-found]
    DEMO_DIR,
    EXTENSION_ID,
    FORM,
    IDENTITY,
    _client,  # pyright: ignore[reportPrivateUsage]
)
from test_filling_cv import (  # type: ignore[import-not-found]
    FRENCH,
    _headline,  # pyright: ignore[reportPrivateUsage]
    _sources,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.database import open_database
from applai.models import AgentRun, Application, CvChange, Offer
from applai.profile import Diffusion, Fact, FactStatus, Profile, load_profile
from applai.settings import SettingsError
from applai.texts.cv import source_dump
from applai.texts.cv_tailoring import (
    AGENT,
    CV_TAILORING_MODEL,
    checked,
    headline_problem,
    store,
    system_prompt,
    tailor_cv,
)
from applai.texts.drafting import draft_application

BULLETS = "experience[0].bullets"  # the demo's: Pipelines, Mise en place, Animation
FORECAST = "Prévision des délais de livraison pour 120 entrepôts."  # F3's, validated
NEVER = Fact(id="F6", text="Travaille chez Ortie Conseil.", status=FactStatus.VALIDATED,
             diffusion=Diffusion.NEVER)  # fmt: skip


CONTRACT_INTRO = yaml.safe_load((DEMO_DIR / "cv" / "cv_fr.yaml").read_text())["summary"]
INTRO = (
    "Data engineer depuis six ans, je construis des pipelines fiables pour la logistique, dont"
    " la prévision des délais de livraison de 120 entrepôts. Je cherche un poste à Lyon."
)
SETTINGS = f"extension_id: {EXTENSION_ID}\n"


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The demo profile with its French CV source and a photo rule; bullets may be reworded."""
    profile = profile_without_cv_sources()
    rule = "cv_photo_rule: Une photo pour les entreprises françaises, sinon aucune.\n"
    (tmp_path / "profile.yaml").write_text(f"{profile}\n{rule}")
    (tmp_path / "settings.yaml").write_text(f"{SETTINGS}cv_reword_bullets: true\n")
    _sources(tmp_path, "fr")
    return tmp_path


@pytest.fixture
def engine(data_dir: Path) -> Iterator[Engine]:
    engine = open_database(data_dir)
    yield engine
    engine.dispose()


def _change(op: str, path: str, order: list[int] | None = None, text: str | None = None,
            facts: tuple[str, ...] = ()) -> dict[str, Any]:  # fmt: skip
    return {"op": op, "path": path, "order": order, "text": text, "facts": list(facts)}


def _tailored(*changes: dict[str, Any], headline: str = "Analytics engineer",
              photo: str = "without", intro: str | None = None,
              intro_facts: tuple[str, ...] = ()) -> AgentResult:  # fmt: skip
    output = {"headline": headline, "photo": photo, "photo_reason": "La règle du profil.",
              "intro": intro, "intro_facts": list(intro_facts),
              "changes": list(changes)}  # fmt: skip
    usage = Usage(model=CV_TAILORING_MODEL, duration_ms=8000, input_tokens=5000, output_tokens=400)
    return AgentResult(output=output, usage=usage)


def _drafted(engine: Engine, data_dir: Path, *results: AgentResult,
             profile: Profile | None = None, title: str = "Analytics engineer",
             company: str = "Pivoine Analytics", contract: str | None = "CDI",
             backend: FakeBackend | None = None) -> int:  # fmt: skip
    """A form_captured application with nothing to draft, drafted: only CV tailoring runs."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}",
                      title=title, company=company, state="accepted",
                      description=FRENCH, contract=contract)  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="form_captured",
                                  form_url=FORM, form_fields=IDENTITY)  # fmt: skip
        session.add(application)
        session.flush()
        application_id = application.id
    runner = AgentRunner(backend or FakeBackend(results))
    draft_application(runner, engine, application_id, profile or load_profile(data_dir), data_dir)
    return application_id


def _filled(data_dir: Path, application_id: int, *results: AgentResult) -> tuple[bytes, Any]:
    """Accept every CV change, check the answers (which plans the fill): the served CV, and
    the application's review."""
    with _client(data_dir, *results) as client:
        draft = client.get(f"/api/applications/{application_id}/draft").json()
        for change in draft["cv_changes"]:
            url = f"/api/applications/{application_id}/cv/changes/{change['id']}"
            assert client.post(url, json={"decision": "accept"}).status_code == 200
        assert client.post(f"/api/applications/{application_id}/answers-checked").status_code == 204
        cv = client.get(f"/api/applications/{application_id}/files/cv")
        assert cv.status_code == 200
        return cv.content, client.get(f"/api/applications/{application_id}/review").json()


def _text(pdf: bytes) -> str:
    return " ".join(" ".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
                    .split())  # fmt: skip


def _run(engine: Engine) -> AgentRun:
    with Session(engine) as session:
        return session.scalars(select(AgentRun).where(AgentRun.agent == AGENT)).one()


def _changes(engine: Engine) -> list[CvChange]:
    with Session(engine) as session:
        return list(session.scalars(select(CvChange).order_by(CvChange.id)))


def _application(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def test_a_headline_a_reorder_and_a_reword_citing_a_validated_fact_reach_the_served_cv(
    engine: Engine, data_dir: Path
):
    tailored = _tailored(
        _change("reorder", BULLETS, order=[2, 0, 1]),
        _change("reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",)),
    )

    application_id = _drafted(engine, data_dir, tailored)
    assert [(c.op, c.path, c.status) for c in _changes(engine)] == [
        ("reorder", BULLETS, "pending"), ("reword", f"{BULLETS}[2]", "pending"),
    ]  # fmt: skip
    pdf, _ = _filled(data_dir, application_id)  # the candidate accepts both

    text = _text(pdf)
    assert "Analytics engineer" in text and _headline("fr", "permanent") not in text
    assert text.index("Prévision des délais") < text.index("refonte de 30") < text.index("Mise en")
    assert "Animation" not in text
    run = _run(engine)
    assert (run.model, run.application_id, run.outcome) == (
        CV_TAILORING_MODEL, application_id, "ok",
    )  # fmt: skip


@pytest.mark.parametrize(("contract", "line"), [
    ("Stage", "Analytics engineer · Stage 6 mois"),
    ("Alternance", "Analytics engineer · Alternance 12 mois"),
    ("CDI", "Analytics engineer"),
])  # fmt: skip
def test_a_tailored_headline_keeps_the_contracts_suffix_on_the_served_cv(
    engine: Engine, data_dir: Path, contract: str, line: str
):
    path = data_dir / "cv" / "cv_fr.yaml"
    source = yaml.safe_load(path.read_text(encoding="utf-8"))
    source["headlines"]["apprenticeship"] = "Alternant data"
    path.write_text(yaml.safe_dump(source, allow_unicode=True), encoding="utf-8")

    application_id = _drafted(engine, data_dir, _tailored(), contract=contract)

    text = _text(_filled(data_dir, application_id)[0])
    assert line in text
    assert f"{line} ·" not in text


def test_a_reword_citing_a_fact_it_may_not_use_or_adding_a_capitalized_word_is_refused(
    engine: Engine, data_dir: Path
):
    profile = load_profile(data_dir)
    profile = profile.model_copy(update={"facts": (*profile.facts, NEVER)})
    tailored = _tailored(
        _change("reword", f"{BULLETS}[0]", text=FORECAST, facts=("F4",)),  # to_confirm
        _change("reword", f"{BULLETS}[1]", text=FORECAST, facts=("F6",)),  # diffusion never
        _change("reword", f"{BULLETS}[2]", text="Prévision pour Ortie Conseil.", facts=("F3",)),
        _change("drop", "experience[1].roles[1].bullets[0]"),
    )

    _drafted(engine, data_dir, tailored, profile=profile)

    assert [(c.op, c.path) for c in _changes(engine)] == [
        ("drop", "experience[1].roles[1].bullets[0]")
    ]
    outcome = _run(engine).outcome
    assert outcome.startswith("refused")
    assert "change 1" in outcome and "F4" in outcome and "to_confirm" in outcome
    assert "change 2" in outcome and "F6" in outcome and "never" in outcome
    assert "change 3" in outcome and "capitalized" in outcome and "Ortie" not in outcome
    assert "change 4" not in outcome


@pytest.mark.parametrize("text", [
    "Prévision pour le client : Ortie.",
    "Prévision pour le client ; Ortie.",
    "Prévision livrée. Ortie conseillée.",
    "Ortie a livré la prévision.",
])  # fmt: skip
def test_an_invented_name_is_refused_wherever_it_stands(engine: Engine, data_dir: Path, text: str):
    tailored = _tailored(_change("reword", f"{BULLETS}[2]", text=text, facts=("F3",)))

    _drafted(engine, data_dir, tailored)

    assert _changes(engine) == []
    outcome = _run(engine).outcome
    assert "capitalized" in outcome and "Ortie" not in outcome


TITLE_45 = "Data Solutions & Automation Engineer Platform"
TITLE_46 = "Data Solutions & Automation Engineer Platforms"


def test_a_headline_of_45_characters_is_accepted_and_46_refused():
    assert (len(TITLE_45), len(TITLE_46)) == (45, 46)

    assert headline_problem(TITLE_45, "Brightlake") is None
    assert headline_problem(TITLE_46, "Brightlake") == "over 45 characters"


@pytest.mark.parametrize("headline", [TITLE_46, "Analytics engineer H/F", "Ingénieur(e) data"])
def test_a_headline_over_45_characters_or_holding_both_forms_is_refused(
    engine: Engine, data_dir: Path, headline: str
):
    application_id = _drafted(engine, data_dir, _tailored(headline=headline))
    pdf, _ = _filled(data_dir, application_id)

    assert _application(engine, application_id).cv_headline is None
    assert "headline" in _run(engine).outcome
    assert _headline("fr", "permanent") in _text(pdf) and headline not in _text(pdf)


INTERNSHIP = "Stage - Portfolio Analytics & AI Intern H/F"  # a fictional offer's title


@pytest.mark.parametrize(
    "headline", ["Portfolio Analytics & AI Intern", "Stagiaire Data Engineer", "Data Engineer CDI"]
)
def test_a_headline_holding_a_contract_word_is_refused(
    engine: Engine, data_dir: Path, headline: str
):
    application_id = _drafted(engine, data_dir, _tailored(headline=headline), title=INTERNSHIP)

    assert _application(engine, application_id).cv_headline is None
    assert "headline: holds a contract word" in _run(engine).outcome


def test_a_headline_holding_the_offers_company_is_refused(engine: Engine, data_dir: Path):
    tailored = _tailored(headline="Data Engineer Brightlake")

    application_id = _drafted(engine, data_dir, tailored, title="Data Engineer - Kafka (H/F) - CDI",
                              company="Brightlake")  # fmt: skip

    assert _application(engine, application_id).cv_headline is None
    assert "headline: holds the company's name" in _run(engine).outcome


def test_the_offers_english_title_cut_short_is_kept_on_a_french_cv(engine: Engine, data_dir: Path):
    headline = "Portfolio Analytics & AI"

    application_id = _drafted(engine, data_dir, _tailored(headline=headline), title=INTERNSHIP,
                              company="Brightlake", contract=None)  # fmt: skip
    pdf, _ = _filled(data_dir, application_id)

    assert _application(engine, application_id).cv_headline == headline
    assert _run(engine).outcome == "ok"
    assert headline in _text(pdf) and _headline("fr", "permanent") not in _text(pdf)


def test_the_offers_title_whole_on_one_line_with_the_internship_suffix_is_kept(
    engine: Engine, data_dir: Path
):
    headline = "Data Solutions & Automation Engineer"

    application_id = _drafted(engine, data_dir, _tailored(headline=headline, photo="with"),
                              title=f"Stage - {headline}", contract="Stage")  # fmt: skip
    pdf, review = _filled(data_dir, application_id)

    assert _application(engine, application_id).cv_headline == headline
    assert _run(engine).outcome == "ok"
    assert f"{headline} · Stage 6 mois" in _text(pdf) and review["cv_warning"] is None


WIDE = "WORKFLOW AUTOMATION AND DATA QUALITY MANAGER"  # 44 capitals: two lines beside the photo


def test_a_headline_whose_title_line_takes_two_lines_is_refused_and_tailoring_again_is_safe(
    engine: Engine, data_dir: Path
):
    tailored = _tailored(headline=WIDE, photo="with", intro=INTRO, intro_facts=("F3",))

    application_id = _drafted(engine, data_dir, tailored, title=f"Stage - {WIDE}", contract="Stage")

    assert _application(engine, application_id).cv_headline is None
    assert "headline: the title line would take two lines" in _run(engine).outcome
    assert [c.op for c in _changes(engine)] == ["intro"]  # the rest of the run is kept
    runner = AgentRunner(FakeBackend([tailored]))
    again = tailor_cv(runner, engine, data_dir, application_id, load_profile(data_dir))
    with Session(engine) as session, session.begin():
        store(session, session.get_one(Application, application_id), again)
    assert _application(engine, application_id).cv_headline is None
    assert [c.op for c in _changes(engine)] == ["intro"]
    pdf, review = _filled(data_dir, application_id)
    assert _headline("fr", "internship") in _text(pdf) and WIDE not in _text(pdf)
    assert review["cv_warning"] is None


@pytest.mark.parametrize("headline", ["IA Engineer", "IA Engineer - Agents", "Senior IA Developer"])
def test_a_headline_mixing_ia_with_an_english_word_is_refused(headline: str):
    assert headline_problem(headline, "Brightlake") == "holds IA next to an English word"


@pytest.mark.parametrize("headline", ["AI Engineer", "Ingénieur IA", "Développeur IA"])
def test_a_headline_writing_ai_or_ia_in_french_only_is_kept(headline: str):
    assert headline_problem(headline, "Brightlake") is None


def test_a_headline_copying_ia_engineer_falls_back_to_the_source_headline(
    engine: Engine, data_dir: Path
):
    tailored = _tailored(headline="IA Engineer - Agents")

    application_id = _drafted(engine, data_dir, tailored, title="IA Engineer - Agents (H/F)",
                              company="Brightlake")  # fmt: skip
    pdf, _ = _filled(data_dir, application_id)

    assert _application(engine, application_id).cv_headline is None
    assert "headline: holds IA next to an English word" in _run(engine).outcome
    assert _headline("fr", "permanent") in _text(pdf) and "IA Engineer" not in _text(pdf)


SYSTEM_PROMPT = system_prompt(reword_bullets=False)


def test_the_prompt_writes_ia_next_to_an_english_word_as_ai():
    assert '"IA" next to an English word (Engineer, Engineering, Developer, Builder)' in (
        " ".join(SYSTEM_PROMPT.split())
    )
    assert '"IA Engineer - Agents (H/F)" → "AI Engineer - Agents"' in SYSTEM_PROMPT


def test_the_prompt_states_the_headline_rules_and_their_examples():
    for rule in ("1. Keep the offer title's own words", "2. Drop what is not the job",
                 "3. When it is still over 45 characters", "4. Masculine form"):  # fmt: skip
        assert rule in SYSTEM_PROMPT
    assert "one title only, at most 45 characters" in " ".join(SYSTEM_PROMPT.split())
    assert "30 characters" not in SYSTEM_PROMPT
    for word in ("Stage", "Intern", "Internship", "Stagiaire", "CDI", "CDD", "Alternance",
                 "Alternant", "Apprenti", "Apprenticeship", "Freelance"):  # fmt: skip
        assert re.search(rf"\b{word}\b", SYSTEM_PROMPT), word
    for offer, short in [
        (INTERNSHIP, "Portfolio Analytics & AI"),
        ("Data Engineer - Kafka (H/F) - CDI", "Data Engineer"),
        ("Alternance - Chargé de projet IA F/H", "Chargé de projet IA"),
        ("Ingénieur(e) IA - Plateforme Workflow - Lyon", "Ingénieur IA Workflow"),
        ("Stage - Data Solutions & Automation Engineer", "Data Solutions & Automation Engineer"),
    ]:  # fmt: skip
        assert f'"{offer}" → "{short}"' in SYSTEM_PROMPT
    assert "translat" in SYSTEM_PROMPT and "masculine" in SYSTEM_PROMPT


LONG = _change("reword", f"{BULLETS}[0]", text=" ".join(["données"] * 900) + ".", facts=("F3",))


def _images(pdf: bytes) -> int:
    return sum(len(page.images) for page in PdfReader(io.BytesIO(pdf)).pages)


def test_photo_with_and_a_photo_file_put_an_image_in_the_cv(engine: Engine, data_dir: Path):
    application_id = _drafted(engine, data_dir, _tailored(photo="with"))

    pdf, review = _filled(data_dir, application_id)

    assert _images(pdf) == 1
    assert review["cv_warning"] is None


def test_photo_unknown_gives_no_image_and_a_warning(engine: Engine, data_dir: Path):
    application_id = _drafted(engine, data_dir, _tailored(photo="unknown"))

    pdf, review = _filled(data_dir, application_id)

    assert _images(pdf) == 0
    assert review["cv_warning"] == "cv_no_photo"
    assert _application(engine, application_id).cv_photo == "unknown"


def test_cv_tailoring_runs_on_the_demo_candidate_as_it_is(tmp_path: Path):
    shutil.copytree(DEMO_DIR, tmp_path / "demo")
    demo = tmp_path / "demo"
    engine = open_database(demo)
    try:
        _drafted(engine, demo, _tailored())

        assert _run(engine).outcome == "ok"
    finally:
        engine.dispose()


def test_the_photo_reason_is_asked_in_french():
    prompt = " ".join(SYSTEM_PROMPT.split())
    assert "photo_reason says why in one sentence, in French" in prompt


def test_an_agent_error_still_drafts_the_application_with_no_change(engine: Engine, data_dir: Path):
    broken = AgentResult(output={"headline": 3}, usage=Usage(model=CV_TAILORING_MODEL))

    application_id = _drafted(engine, data_dir, broken)

    application = _application(engine, application_id)
    assert (application.state, application.draft_error) == ("drafted", None)
    assert (application.cv_headline, application.cv_photo) == (None, None)
    assert _changes(engine) == []
    assert _run(engine).outcome == "schema_mismatch"


def test_the_agent_gets_the_contracts_intro_and_an_intro_citing_facts_reaches_the_served_cv(
    engine: Engine, data_dir: Path
):
    backend = FakeBackend([_tailored(intro=INTRO, intro_facts=("F3",))])

    application_id = _drafted(engine, data_dir, title="Data engineer", backend=backend)

    sent = json.loads(backend.specs[0].input)["cv"]
    assert sent["intro"] == CONTRACT_INTRO
    assert sent["intro_max_characters"] == int(1.2 * len(CONTRACT_INTRO))
    [intro] = _changes(engine)
    assert (intro.op, intro.path, intro.old_text, intro.new_text, intro.facts) == (
        "intro", "summary", CONTRACT_INTRO, INTRO, ["F3"],
    )  # fmt: skip
    text = _text(_filled(data_dir, application_id)[0])
    assert "Data engineer depuis six ans" in text and "livraison de 120 entrepôts" in text
    assert "réduit de 40" not in text
    assert _run(engine).outcome == "ok"


@pytest.mark.parametrize(("intro", "facts", "reason"), [
    (INTRO, (), "intro: cites no fact"),
    (INTRO.replace("Lyon", "Ortie"), ("F3",), "intro: holds a capitalized word or a number"),
    (INTRO.replace("120", "130"), ("F3",), "intro: holds a capitalized word or a number"),
    (INTRO + " " + INTRO, ("F3",), "intro: longer than the contract's intro plus 20 %"),
    (INTRO.replace(", dont", " \N{EM DASH} dont"), ("F3",), "intro: holds an em or en dash"),
])  # fmt: skip
def test_an_intro_without_facts_inventing_or_too_long_is_refused_and_tailoring_again_is_safe(
    engine: Engine, data_dir: Path, intro: str, facts: tuple[str, ...], reason: str
):
    application_id = _drafted(engine, data_dir, _tailored(intro=intro, intro_facts=facts))

    assert _changes(engine) == []
    outcome = _run(engine).outcome
    assert outcome.startswith("refused: ") and reason in outcome and "Ortie" not in outcome
    runner = AgentRunner(FakeBackend([_tailored(intro=INTRO, intro_facts=("F3",))] * 2))
    for _ in range(2):
        tailored = tailor_cv(runner, engine, data_dir, application_id, load_profile(data_dir))
        with Session(engine) as session, session.begin():
            store(session, session.get_one(Application, application_id), tailored)
    assert [(c.op, c.new_text) for c in _changes(engine)] == [("intro", INTRO)]


LONG_SOURCE_INTRO_WORDS = 330  # the CV holds one page with it, two with 20 % more (392 words)


def _long_intro(data_dir: Path, words: int) -> str:
    """The CV source's intro made of words, and an intro 20 % longer the agent returns."""
    path = data_dir / "cv" / "cv_fr.yaml"
    source = yaml.safe_load(path.read_text(encoding="utf-8"))
    source["summary"] = " ".join(["données"] * words) + "."
    path.write_text(yaml.safe_dump(source, allow_unicode=True), encoding="utf-8")
    return " ".join(["données"] * int(words * 1.19)) + "."


def test_an_intro_that_puts_the_cv_over_one_page_is_refused_and_the_contracts_kept(
    engine: Engine, data_dir: Path
):
    intro = _long_intro(data_dir, LONG_SOURCE_INTRO_WORDS)

    application_id = _drafted(engine, data_dir, _tailored(intro=intro, intro_facts=("F3",)))

    assert _changes(engine) == []
    assert "intro: the CV would be over one page" in _run(engine).outcome
    pdf, review = _filled(data_dir, application_id)
    assert len(PdfReader(io.BytesIO(pdf)).pages) == 1 and review["cv_warning"] is None


def test_a_render_that_fails_at_tailoring_refuses_the_intro_and_says_so(
    engine: Engine, data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError("renderer down")

    monkeypatch.setattr("applai.texts.cv_tailoring.render_cv", broken)

    application_id = _drafted(engine, data_dir, _tailored(intro=INTRO, intro_facts=("F3",)))

    assert _changes(engine) == []
    assert _application(engine, application_id).cv_headline is None
    outcome = _run(engine).outcome
    assert outcome.startswith("refused: ") and "page count could not be checked" in outcome
    assert "headline: its lines could not be counted" in outcome

    monkeypatch.undo()
    runner = AgentRunner(FakeBackend([_tailored(intro=INTRO, intro_facts=("F3",))] * 2))
    for _ in range(2):  # a retry keeps the intro once
        tailored = tailor_cv(runner, engine, data_dir, application_id, load_profile(data_dir))
        with Session(engine) as session, session.begin():
            store(session, session.get_one(Application, application_id), tailored)
    assert [c.op for c in _changes(engine)] == ["intro"]
    assert _application(engine, application_id).cv_headline == "Analytics engineer"


def test_without_the_setting_bullets_are_not_reworded_nor_dropped(engine: Engine, data_dir: Path):
    (data_dir / "settings.yaml").write_text(SETTINGS)
    changes = (
        _change("reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",)),
        _change("drop", f"{BULLETS}[1]"),
        _change("reorder", BULLETS, order=[2, 0, 1]),
    )
    backend = FakeBackend([_tailored(*changes), _tailored(changes[2])])  # fmt: skip

    refused = _drafted(engine, data_dir, backend=backend)  # the schema refuses the run
    application_id = _drafted(engine, data_dir, backend=backend)

    spec = backend.specs[0]
    assert spec.json_schema["properties"]["changes"]["items"]["properties"]["op"] == {
        "enum": ["reorder"]
    }
    assert "reword:" not in spec.system_prompt and "drop:" not in spec.system_prompt
    assert _application(engine, refused).cv_photo is None
    assert [(c.op, c.application_id) for c in _changes(engine)] == [("reorder", application_id)]
    assert _application(engine, application_id).cv_headline == "Analytics engineer"
    data = source_dump(data_dir, "cv/cv_fr.yaml")
    kept, refusals = checked(_tailored(*changes).output, data, load_profile(data_dir),
                             "Pivoine Analytics", "permanent", reword_bullets=False)  # fmt: skip
    assert [c.op for c in kept.changes] == ["reorder"]
    assert refusals == [f"change {n}: rewording and dropping bullets is off" for n in (1, 2)]
    on = FakeBackend([_tailored()])
    (data_dir / "settings.yaml").write_text(f"{SETTINGS}cv_reword_bullets: true\n")
    _drafted(engine, data_dir, backend=on)
    assert on.specs[0].json_schema["properties"]["changes"]["items"]["properties"]["op"] == {
        "enum": ["reorder", "reword", "drop"]
    }
    assert "reword:" in on.specs[0].system_prompt


def test_an_invalid_setting_fails_drafting_visibly_and_drafting_again_is_safe(
    engine: Engine, data_dir: Path
):
    (data_dir / "settings.yaml").write_text(f"{SETTINGS}cv_reword_bullets: oui\n")
    backend = FakeBackend([_tailored()])

    with pytest.raises(SettingsError):
        _drafted(engine, data_dir, backend=backend)

    application = _application(engine, 1)
    assert application.state == "form_captured" and backend.specs == []
    assert application.draft_error == "settings.yaml: cv_reword_bullets must be true or false"
    (data_dir / "settings.yaml").write_text(SETTINGS)
    draft_application(AgentRunner(backend), engine, 1, load_profile(data_dir), data_dir)
    assert _application(engine, 1).state == "drafted" and len(backend.specs) == 1
