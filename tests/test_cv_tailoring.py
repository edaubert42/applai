"""CV tailoring: an agent adapts a copy of the chosen CV to the offer, code checks each change."""

import io
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from cv_tailoring import (
    BULLETS,
    CONTRACT_INTRO,
    FORECAST,
    INTRO,
    SETTINGS,
    TITLE_46,
    WIDE,
    cv_application,
    cv_change,
    cv_changes,
    drafted,
    flat_text,
    images,
    tailored_cv,
)
from cv_tailoring import data_dir as data_dir  # fixture
from demo_cv import demo_headline
from demo_profile import DEMO_DIR
from pivoine_filling import filling_client
from pypdf import PdfReader
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.database import open_database
from applai.headline import headline_problem
from applai.models import AgentRun, Application
from applai.profile import Diffusion, Fact, FactStatus, load_profile
from applai.settings import SettingsError
from applai.texts.cv_tailoring import (
    AGENT,
    CV_TAILORING_MODEL,
    store,
    system_prompt,
    tailor_cv,
)
from applai.texts.draft.cv_checks import checked
from applai.texts.drafting import draft_application
from applai.texts.pdf.cv_source import source_dump

NEVER = Fact(id="F6", text="Travaille chez Ortie Conseil.", status=FactStatus.VALIDATED,
             diffusion=Diffusion.NEVER)  # fmt: skip


def _filled(data_dir: Path, application_id: int, *results: AgentResult) -> tuple[bytes, Any]:
    """Accept every CV change, check the answers (which plans the fill): the served CV, and
    the application's review."""
    with filling_client(data_dir, *results) as client:
        draft = client.get(f"/api/applications/{application_id}/draft").json()
        for change in draft["cv_changes"]:
            url = f"/api/applications/{application_id}/cv/changes/{change['id']}"
            assert client.post(url, json={"decision": "accept"}).status_code == 200
        assert client.post(f"/api/applications/{application_id}/answers-checked").status_code == 204
        cv = client.get(f"/api/applications/{application_id}/files/cv")
        assert cv.status_code == 200
        return cv.content, client.get(f"/api/applications/{application_id}/review").json()


def _run(engine: Engine) -> AgentRun:
    """The tailoring's run, the first one when its intro was asked again."""
    with Session(engine) as session:
        query = select(AgentRun).where(AgentRun.agent == AGENT).order_by(AgentRun.id).limit(1)
        return session.scalars(query).one()


def test_a_headline_a_reorder_and_a_reword_citing_a_validated_fact_reach_the_served_cv(
    engine: Engine, data_dir: Path
):
    tailored = tailored_cv(
        cv_change("reorder", BULLETS, order=[2, 0, 1]),
        cv_change("reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",)),
    )

    application_id = drafted(engine, data_dir, tailored)
    assert [(c.op, c.path, c.status) for c in cv_changes(engine)] == [
        ("reorder", BULLETS, "pending"), ("reword", f"{BULLETS}[2]", "pending"),
    ]  # fmt: skip
    pdf, _ = _filled(data_dir, application_id)  # the candidate accepts both

    text = flat_text(pdf)
    assert "Analytics engineer" in text and demo_headline("fr", "permanent") not in text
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

    application_id = drafted(engine, data_dir, tailored_cv(), contract=contract)

    text = flat_text(_filled(data_dir, application_id)[0])
    assert line in text
    assert f"{line} ·" not in text


def test_a_reword_citing_a_fact_it_may_not_use_or_adding_a_capitalized_word_is_refused(
    engine: Engine, data_dir: Path
):
    profile = load_profile(data_dir)
    profile = profile.model_copy(update={"facts": (*profile.facts, NEVER)})
    tailored = tailored_cv(
        cv_change("reword", f"{BULLETS}[0]", text=FORECAST, facts=("F4",)),  # to_confirm
        cv_change("reword", f"{BULLETS}[1]", text=FORECAST, facts=("F6",)),  # diffusion never
        cv_change("reword", f"{BULLETS}[2]", text="Prévision pour Ortie Conseil.", facts=("F3",)),
        cv_change("drop", "experience[1].roles[1].bullets[0]"),
    )

    drafted(engine, data_dir, tailored, profile=profile)

    assert [(c.op, c.path) for c in cv_changes(engine)] == [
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
    tailored = tailored_cv(cv_change("reword", f"{BULLETS}[2]", text=text, facts=("F3",)))

    drafted(engine, data_dir, tailored)

    assert cv_changes(engine) == []
    outcome = _run(engine).outcome
    assert "capitalized" in outcome and "Ortie" not in outcome


@pytest.mark.parametrize("headline", [TITLE_46, "Analytics engineer H/F", "Ingénieur(e) data"])
def test_a_headline_over_45_characters_or_holding_both_forms_is_refused(
    engine: Engine, data_dir: Path, headline: str
):
    application_id = drafted(engine, data_dir, tailored_cv(headline=headline))
    pdf, _ = _filled(data_dir, application_id)

    assert cv_application(engine, application_id).cv_headline is None
    assert "headline" in _run(engine).outcome
    assert demo_headline("fr", "permanent") in flat_text(pdf) and headline not in flat_text(pdf)


INTERNSHIP = "Stage - Portfolio Analytics & AI Intern H/F"  # a fictional offer's title


@pytest.mark.parametrize(
    "headline", ["Portfolio Analytics & AI Intern", "Stagiaire Data Engineer", "Data Engineer CDI"]
)
def test_a_headline_holding_a_contract_word_is_refused(
    engine: Engine, data_dir: Path, headline: str
):
    application_id = drafted(engine, data_dir, tailored_cv(headline=headline), title=INTERNSHIP)

    assert cv_application(engine, application_id).cv_headline is None
    assert "headline: holds a contract word" in _run(engine).outcome


def test_a_headline_holding_the_offers_company_is_refused(engine: Engine, data_dir: Path):
    tailored = tailored_cv(headline="Data Engineer Brightlake")

    application_id = drafted(engine, data_dir, tailored, title="Data Engineer - Kafka (H/F) - CDI",
                              company="Brightlake")  # fmt: skip

    assert cv_application(engine, application_id).cv_headline is None
    assert "headline: holds the company's name" in _run(engine).outcome


def test_the_offers_english_title_cut_short_is_kept_on_a_french_cv(engine: Engine, data_dir: Path):
    headline = "Portfolio Analytics & AI"

    application_id = drafted(engine, data_dir, tailored_cv(headline=headline), title=INTERNSHIP,
                              company="Brightlake", contract=None)  # fmt: skip
    pdf, _ = _filled(data_dir, application_id)

    assert cv_application(engine, application_id).cv_headline == headline
    assert _run(engine).outcome == "ok"
    assert headline in flat_text(pdf) and demo_headline("fr", "permanent") not in flat_text(pdf)


def test_the_offers_title_whole_on_one_line_with_the_internship_suffix_is_kept(
    engine: Engine, data_dir: Path
):
    headline = "Data Solutions & Automation Engineer"

    application_id = drafted(engine, data_dir, tailored_cv(headline=headline, photo="with"),
                              title=f"Stage - {headline}", contract="Stage")  # fmt: skip
    pdf, review = _filled(data_dir, application_id)

    assert cv_application(engine, application_id).cv_headline == headline
    assert _run(engine).outcome == "ok"
    assert f"{headline} · Stage 6 mois" in flat_text(pdf) and review["cv_warning"] is None


def test_a_headline_whose_title_line_takes_two_lines_is_refused_and_tailoring_again_is_safe(
    engine: Engine, data_dir: Path
):
    tailored = tailored_cv(headline=WIDE, photo="with", intro=INTRO, intro_facts=("F3",))

    application_id = drafted(engine, data_dir, tailored, title=f"Stage - {WIDE}", contract="Stage")

    assert cv_application(engine, application_id).cv_headline is None
    assert "headline: the title line would take two lines" in _run(engine).outcome
    assert [c.op for c in cv_changes(engine)] == ["intro"]  # the rest of the run is kept
    runner = AgentRunner(FakeBackend([tailored]))
    again = tailor_cv(runner, engine, data_dir, application_id, load_profile(data_dir))
    with Session(engine) as session, session.begin():
        store(session, session.get_one(Application, application_id), again)
    assert cv_application(engine, application_id).cv_headline is None
    assert [c.op for c in cv_changes(engine)] == ["intro"]
    pdf, review = _filled(data_dir, application_id)
    assert demo_headline("fr", "internship") in flat_text(pdf) and WIDE not in flat_text(pdf)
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
    tailored = tailored_cv(headline="IA Engineer - Agents")

    application_id = drafted(engine, data_dir, tailored, title="IA Engineer - Agents (H/F)",
                              company="Brightlake")  # fmt: skip
    pdf, _ = _filled(data_dir, application_id)

    assert cv_application(engine, application_id).cv_headline is None
    assert "headline: holds IA next to an English word" in _run(engine).outcome
    assert demo_headline("fr", "permanent") in flat_text(pdf) and "IA Engineer" not in flat_text(
        pdf
    )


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


LONG = cv_change("reword", f"{BULLETS}[0]", text=" ".join(["données"] * 900) + ".", facts=("F3",))


def test_photo_with_and_a_photo_file_put_an_image_in_the_cv(engine: Engine, data_dir: Path):
    application_id = drafted(engine, data_dir, tailored_cv(photo="with"))

    pdf, review = _filled(data_dir, application_id)

    assert images(pdf) == 1
    assert review["cv_warning"] is None


def test_photo_unknown_gives_no_image_and_a_warning(engine: Engine, data_dir: Path):
    application_id = drafted(engine, data_dir, tailored_cv(photo="unknown"))

    pdf, review = _filled(data_dir, application_id)

    assert images(pdf) == 0
    assert review["cv_warning"] == "cv_no_photo"
    assert cv_application(engine, application_id).cv_photo == "unknown"


def test_cv_tailoring_runs_on_the_demo_candidate_as_it_is(tmp_path: Path):
    shutil.copytree(DEMO_DIR, tmp_path / "demo")
    demo = tmp_path / "demo"
    engine = open_database(demo)
    try:
        drafted(engine, demo, tailored_cv())

        assert _run(engine).outcome == "ok"
    finally:
        engine.dispose()


def test_the_photo_reason_is_asked_in_french():
    prompt = " ".join(SYSTEM_PROMPT.split())
    assert "photo_reason says why in one sentence, in French" in prompt


def test_an_agent_error_still_drafts_the_application_with_no_change(engine: Engine, data_dir: Path):
    broken = AgentResult(output={"headline": 3}, usage=Usage(model=CV_TAILORING_MODEL))

    application_id = drafted(engine, data_dir, broken)

    application = cv_application(engine, application_id)
    assert (application.state, application.draft_error) == ("drafted", None)
    assert (application.cv_headline, application.cv_photo) == (None, None)
    assert cv_changes(engine) == []
    assert _run(engine).outcome == "schema_mismatch"


def test_the_agent_gets_the_contracts_intro_and_an_intro_citing_facts_reaches_the_served_cv(
    engine: Engine, data_dir: Path
):
    backend = FakeBackend([tailored_cv(intro=INTRO, intro_facts=("F3",))])

    application_id = drafted(engine, data_dir, title="Data engineer", backend=backend)

    sent = json.loads(backend.specs[0].input)["cv"]
    assert sent["intro"] == CONTRACT_INTRO
    assert sent["intro_max_characters"] == int(1.2 * len(CONTRACT_INTRO))
    [intro] = cv_changes(engine)
    assert (intro.op, intro.path, intro.old_text, intro.new_text, intro.facts) == (
        "intro", "summary", CONTRACT_INTRO, INTRO, ["F3"],
    )  # fmt: skip
    text = flat_text(_filled(data_dir, application_id)[0])
    assert "Data engineer depuis six ans" in text and "livraison de 120 entrepôts" in text
    assert "réduit de 40" not in text
    assert _run(engine).outcome == "ok"


@pytest.mark.parametrize(("intro", "facts", "reason"), [
    (INTRO, (), "intro: cites no fact"),
    (INTRO.replace("Lyon", "Ortie"), ("F3",), "intro: holds a capitalized word or a number"),
    (INTRO.replace("120", "130"), ("F3",), "intro: holds a capitalized word or a number"),
    (INTRO.replace("Je cherche", "Ortie cherche"), ("F3",), "intro: holds a capitalized word"),
    (INTRO.replace("Je cherche", "130 fois, je cherche"), ("F3",), "intro: holds a capitalized"),
    (INTRO + " " + INTRO, ("F3",), "intro: longer than the contract's intro plus 20 %"),
    (INTRO.replace(", dont", " \N{EM DASH} dont"), ("F3",), "intro: holds an em or en dash"),
])  # fmt: skip
def test_an_intro_without_facts_inventing_or_too_long_is_refused_and_tailoring_again_is_safe(
    engine: Engine, data_dir: Path, intro: str, facts: tuple[str, ...], reason: str
):
    application_id = drafted(engine, data_dir, tailored_cv(intro=intro, intro_facts=facts))

    assert cv_changes(engine) == []
    outcome = _run(engine).outcome
    assert outcome.startswith("refused: ") and reason in outcome and "Ortie" not in outcome
    runner = AgentRunner(FakeBackend([tailored_cv(intro=INTRO, intro_facts=("F3",))] * 2))
    for _ in range(2):
        tailored = tailor_cv(runner, engine, data_dir, application_id, load_profile(data_dir))
        with Session(engine) as session, session.begin():
            store(session, session.get_one(Application, application_id), tailored)
    assert [(c.op, c.new_text) for c in cv_changes(engine)] == [("intro", INTRO)]


# « depuis » is in the CV, « forecast » in F3: both in lowercase only.
LOWERCASE_WORDS = ["Depuis", "Forecast"]


def _two_parts(between: str, word: str) -> AgentResult:
    intro = f"Ingénieure data à Lyon{between}{word} six ans, je construis des pipelines fiables."
    return tailored_cv(intro=intro, intro_facts=("F3",))


@pytest.mark.parametrize("word", LOWERCASE_WORDS)
@pytest.mark.parametrize("end", [". ", " ! ", "\N{NO-BREAK SPACE}? ", "… ", "... ", "\n"])
def test_an_intro_sentence_may_start_with_a_word_known_in_lowercase(
    engine: Engine, data_dir: Path, end: str, word: str
):
    drafted(engine, data_dir, _two_parts(end, word))

    assert [c.op for c in cv_changes(engine)] == ["intro"]
    assert _run(engine).outcome == "ok"


@pytest.mark.parametrize("word", LOWERCASE_WORDS)
@pytest.mark.parametrize("between", [" ", ", ", " : ", " ; ", ",\n", " :\n", " ;\n", ".", "., "])
def test_a_word_known_in_lowercase_is_refused_capitalized_inside_a_sentence(
    engine: Engine, data_dir: Path, between: str, word: str
):
    drafted(engine, data_dir, _two_parts(between, word))

    assert cv_changes(engine) == []
    assert "intro: holds a capitalized word" in _run(engine).outcome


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

    application_id = drafted(engine, data_dir, tailored_cv(intro=intro, intro_facts=("F3",)))

    assert cv_changes(engine) == []
    assert "intro: the CV would be over one page" in _run(engine).outcome
    pdf, review = _filled(data_dir, application_id)
    assert len(PdfReader(io.BytesIO(pdf)).pages) == 1 and review["cv_warning"] is None


def test_a_render_that_fails_at_tailoring_refuses_the_intro_and_says_so(
    engine: Engine, data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError("renderer down")

    monkeypatch.setattr("applai.texts.cv_tailoring.render_cv", broken)

    application_id = drafted(engine, data_dir, tailored_cv(intro=INTRO, intro_facts=("F3",)))

    assert cv_changes(engine) == []
    assert cv_application(engine, application_id).cv_headline is None
    outcome = _run(engine).outcome
    assert outcome.startswith("refused: ") and "page count could not be checked" in outcome
    assert "headline: its lines could not be counted" in outcome

    monkeypatch.undo()
    runner = AgentRunner(FakeBackend([tailored_cv(intro=INTRO, intro_facts=("F3",))] * 2))
    for _ in range(2):  # a retry keeps the intro once
        tailored = tailor_cv(runner, engine, data_dir, application_id, load_profile(data_dir))
        with Session(engine) as session, session.begin():
            store(session, session.get_one(Application, application_id), tailored)
    assert [c.op for c in cv_changes(engine)] == ["intro"]
    assert cv_application(engine, application_id).cv_headline == "Analytics engineer"


def test_without_the_setting_bullets_are_not_reworded_nor_dropped(engine: Engine, data_dir: Path):
    (data_dir / "settings.yaml").write_text(SETTINGS)
    changes = (
        cv_change("reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",)),
        cv_change("drop", f"{BULLETS}[1]"),
        cv_change("reorder", BULLETS, order=[2, 0, 1]),
    )
    backend = FakeBackend([tailored_cv(*changes), tailored_cv(changes[2])])  # fmt: skip

    refused = drafted(engine, data_dir, backend=backend)  # the schema refuses the run
    application_id = drafted(engine, data_dir, backend=backend)

    spec = backend.specs[0]
    assert spec.json_schema["properties"]["changes"]["items"]["properties"]["op"] == {
        "enum": ["reorder"]
    }
    assert "reword:" not in spec.system_prompt and "drop:" not in spec.system_prompt
    assert cv_application(engine, refused).cv_photo is None
    assert [(c.op, c.application_id) for c in cv_changes(engine)] == [("reorder", application_id)]
    assert cv_application(engine, application_id).cv_headline == "Analytics engineer"
    data = source_dump(data_dir, "cv/cv_fr.yaml")
    kept, refusals = checked(tailored_cv(*changes).output, data, load_profile(data_dir),
                             ("Pivoine Analytics", "permanent"), reword_bullets=False)  # fmt: skip
    assert [c.op for c in kept.changes] == ["reorder"]
    assert refusals == [f"change {n}: rewording and dropping bullets is off" for n in (1, 2)]
    on = FakeBackend([tailored_cv()])
    (data_dir / "settings.yaml").write_text(f"{SETTINGS}cv_reword_bullets: true\n")
    drafted(engine, data_dir, backend=on)
    assert on.specs[0].json_schema["properties"]["changes"]["items"]["properties"]["op"] == {
        "enum": ["reorder", "reword", "drop"]
    }
    assert "reword:" in on.specs[0].system_prompt


def test_an_invalid_setting_fails_drafting_visibly_and_drafting_again_is_safe(
    engine: Engine, data_dir: Path
):
    (data_dir / "settings.yaml").write_text(f"{SETTINGS}cv_reword_bullets: oui\n")
    backend = FakeBackend([tailored_cv()])

    with pytest.raises(SettingsError):
        drafted(engine, data_dir, backend=backend)

    application = cv_application(engine, 1)
    assert application.state == "form_captured" and backend.specs == []
    assert application.draft_error == "settings.yaml: cv_reword_bullets must be true or false"
    (data_dir / "settings.yaml").write_text(SETTINGS)
    draft_application(AgentRunner(backend), engine, 1, load_profile(data_dir), data_dir)
    assert cv_application(engine, 1).state == "drafted" and len(backend.specs) == 1
