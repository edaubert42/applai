"""Every non-fact source the form_filler can put in rests_on has a label in each locale: the
validation screen never shows a raw id or the raw JSON of a source (#931: « Fait employers :
{...} »). The form_filler's own run gives the sources; the screen's source and the locales are
read as files, as test_scan_error_locales does."""

import json
import re
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session
from test_form_filler import engine as engine  # type: ignore[import-not-found]  # fixture
from test_form_filler import profile as profile  # type: ignore[import-not-found]  # fixture
from test_form_filler_employers import (  # type: ignore[import-not-found]
    BLANK,
    EMPLOYERS,
    FR,
    REVIEWED,
    _asking,  # pyright: ignore[reportPrivateUsage]
    _employers,  # pyright: ignore[reportPrivateUsage]
    _filled_and_reviewed,  # pyright: ignore[reportPrivateUsage]
    _page,  # pyright: ignore[reportPrivateUsage]
)

from applai.form.choice_answers import CANDIDATE
from applai.form.form_filler import NON_FACT_SOURCES
from applai.models import Application, Offer

ROOT = Path(__file__).parents[1]
SCREEN = ROOT / "frontend" / "src" / "final-validation" / "FinalValidationScreen.tsx"
LOCALES = ROOT / "frontend" / "src" / "locales"
LANGUAGES = ("en", "fr")
JSON_TEXT = ("targets", "base_answers", "employers")  # their text is JSON: the screen names them
# restsOn's branch of a source: its id, the label key it returns and the values it fills in.
BRANCH = re.compile(
    r'if \(id === "(?P<id>[^"]+)"\) return t\("(?P<key>[\w.]+)"(?:, \{(?P<given>.*?)\})?\);'
)


def _labels(screen: str, locales: Path) -> dict[str, dict[str, str]]:
    """Per language, the label restsOn gives each source it names: its sentence in the locale,
    with a mark where the screen fills in nothing for a placeholder; a missing sentence is
    absent."""
    words = {
        language: json.loads((locales / f"{language}.json").read_text(encoding="utf-8"))
        for language in LANGUAGES
    }
    labels: dict[str, dict[str, str]] = {language: {} for language in LANGUAGES}
    for branch in BRANCH.finditer(screen):
        given = {name.strip() for name in re.findall(r"(\w+)\s*:", branch["given"] or "")}
        for language in LANGUAGES:
            sentence = words[language].get(branch["key"])
            if sentence is None:
                continue
            for name in re.findall(r"\{(\w+)\}", sentence):
                if name not in given:
                    sentence = sentence.replace(f"{{{name}}}", "{?}")
            labels[language][branch["id"]] = sentence
    return labels


def _unlabelled(sources: list[str], screen: str, locales: Path) -> dict[str, list[str]]:
    """Per language, the sources the screen shows raw: no branch or no sentence for them, a
    placeholder it leaves unfilled, or the JSON text of one that has any."""
    labels = _labels(screen, locales)
    given = {b["id"]: b["given"] for b in BRANCH.finditer(screen)}
    return {
        language: sorted(
            source
            for source in sources
            if source not in labels[language]
            or "{?}" in labels[language][source]
            or (source in JSON_TEXT and given[source])
        )
        for language in LANGUAGES
    }


def _emitted(tmp_path: Path, engine: Engine) -> list[str]:
    """The non-fact sources the form_filler's run lets a pick rest on: its schema's, less the
    ids of the profile's facts."""
    _employers(tmp_path, EMPLOYERS)
    application_id = _asking(engine, "Exemple Auto", FR)
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.execute(
            update(Offer)
            .where(Offer.id == offer_id)
            .values(contract="CDI", source="alert_jobteaser")
        )
    backend, _ = _filled_and_reviewed(
        tmp_path, engine, application_id, _page("Non", BLANK), REVIEWED
    )
    [pick, _blank] = backend.specs[0].json_schema["properties"]["choices"]["properties"]["2"][
        "anyOf"
    ]
    return [s for s in pick["properties"]["rests_on"]["enum"] if not re.fullmatch(r"F\d+", s)]


def test_the_sources_the_form_filler_lists_are_the_ones_it_can_emit(tmp_path: Path, engine: Engine):
    assert sorted(_emitted(tmp_path, engine)) == sorted(NON_FACT_SOURCES)


@pytest.mark.parametrize("language", LANGUAGES)
def test_every_non_fact_source_has_a_label_in_the_validation_screen(language: str):
    sources = [*NON_FACT_SOURCES, CANDIDATE]  # a pick the candidate made in Review is shown too
    screen = SCREEN.read_text(encoding="utf-8")
    assert _unlabelled(sources, screen, LOCALES)[language] == []


SCREEN_OF_ONE = (
    'if (id === "city") return t("validation.choices.city", { city: value });\n'
    'if (id === "employers") return t("validation.choices.employers", { text: value });\n'
)


def _locales(tmp_path: Path, **keys: dict[str, str]) -> Path:
    directory = tmp_path / "locales"
    directory.mkdir()
    for language in LANGUAGES:
        words: dict[str, Any] = keys.get(language, {})
        (directory / f"{language}.json").write_text(json.dumps(words), encoding="utf-8")
    return directory


def test_a_source_with_no_branch_in_the_screen_is_reported(tmp_path: Path):
    both = {"validation.choices.city": "Your city: {city}"}
    locales = _locales(tmp_path, en=both, fr=both)
    assert _unlabelled(["city", "targets"], SCREEN_OF_ONE, locales) == {
        "en": ["targets"],
        "fr": ["targets"],
    }


def test_a_source_with_no_sentence_in_one_locale_is_reported(tmp_path: Path):
    locales = _locales(tmp_path, en={"validation.choices.city": "Your city: {city}"})
    assert _unlabelled(["city"], SCREEN_OF_ONE, locales) == {"en": [], "fr": ["city"]}


def test_a_sentence_with_a_placeholder_the_screen_does_not_fill_is_reported(tmp_path: Path):
    both = {"validation.choices.city": "Your city: {town}"}
    assert _unlabelled(["city"], SCREEN_OF_ONE, _locales(tmp_path, en=both, fr=both)) == {
        "en": ["city"],
        "fr": ["city"],
    }


def test_a_source_whose_text_is_json_is_reported_when_the_screen_fills_it_in(tmp_path: Path):
    both = {"validation.choices.employers": "Your past employers: {text}"}
    locales = _locales(tmp_path, en=both, fr=both)
    assert _unlabelled(["employers"], SCREEN_OF_ONE, locales) == {
        "en": ["employers"],
        "fr": ["employers"],
    }
