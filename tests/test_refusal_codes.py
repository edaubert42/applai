"""The routes the extension words (copilot's start and preview, the scan of a page, Take over, the
send recorded by hand, a text's rewrite, variants, pick and new answer, the CV's title line and
intro) refuse with a code, and each code has a sentence where it shows."""

import json
import re
import shutil
from pathlib import Path
from typing import Any, cast

import pytest
from copilot_choice_pages import FIELDS, PAGE, URL, application_of, copilot_application
from copilot_choice_pages import data_dir as data_dir  # fixture
from copilot_pages import EXTENSION, NOON, copilot
from fastapi.testclient import TestClient
from pivoine_filling import IDENTITY, filling_client
from sqlalchemy import Engine, func, select
from sqlalchemy.orm import Session

from applai import headline
from applai.agents import AgentRunner
from applai.app import create_app
from applai.apply import copilot as copilot_apply
from applai.form.fill_queue import FORM_FILLER
from applai.models import Application, Label, Offer

ROOT = Path(__file__).parents[1]
MODULES = [
    ROOT / "src" / "applai" / f"{name}.py"
    for name in (
        "apply/copilot_take_over",
        "apply/copilot",
        "apply/by_hand",
        "apply/copilot_send",
        "api/apply",
        "api/deps",
        "api/texts",
        "api/form",
        "apply/code_refill",
        "apply/copilot_question",
        "texts/adjust",
        "texts/drafting",
        "texts/variants",
        "texts/gate/rewrite",
        "texts/gate/cv",
        "form/cv_headline",
        "headline",
    )
]
EXTENSION_LOCALES = ROOT / "extension" / "locales"
WEB_LOCALES = ROOT / "frontend" / "src" / "locales"
WEB_CODES = ("refused_tab_closed", "refused_by_hand")  # a resume's refusal, on the board
CODE = r"[\"'](refused_[a-z_]+(?::[a-z]+)?)"
CODES = (
    {"sent", "by_company", "dropped", "validated", "elsewhere", "still_working"}  # Take over's
    | {"tab_lost", "tab_gone", "other_tab", "tab_closed", "by_hand", "not_copilot"}
    | {"no_offer", "unreadable", "dropped_on", "demo", "watch_off", "added_meanwhile", "filling"}
    | {"language_chosen:fr", "language_chosen:en", "no_cv:fr", "no_cv:en"}
    | {"drafting", "planning", "texts_closed", "changed", "no_fact", "unread_box"}  # a text's
    | {"no_variant", "retry"}
    | {"headline_empty", "headline_contract", "headline_company", "headline_long"}  # the CV's
    | {"headline_two_forms", "headline_ia", "headline_two_lines", "intro_empty", "intro_long"}
)


def _codes(modules: list[Path]) -> set[str]:
    return {c for path in modules for c in re.findall(CODE, path.read_text(encoding="utf-8"))}


def _missing(modules: list[Path], extension: Path, web: Path) -> list[str]:
    """Each dictionary's codes with no `message.<code>` key, a value after ":" keyed after "."."""
    missing: list[str] = []
    for language in ("en", "fr"):
        script = (extension / f"{language}.js").read_text(encoding="utf-8")
        words = json.loads(script.removeprefix("export default ").rstrip().removesuffix(";"))
        page = json.loads((web / f"{language}.json").read_text(encoding="utf-8"))
        for name, codes, keys in (("extension", _codes(modules), words), ("web", WEB_CODES, page)):
            unsaid = [c for c in sorted(codes) if f"message.{c.replace(':', '.')}" not in keys]
            missing += [f"{name}/{language}: {code}" for code in unsaid]
    return missing


def test_the_codes_read_are_every_refusal_of_these_routes():
    assert _codes(MODULES) == {f"refused_{code}" for code in CODES}


def test_every_refusal_code_has_a_sentence_wherever_it_shows():
    assert _missing(MODULES, EXTENSION_LOCALES, WEB_LOCALES) == []


@pytest.mark.parametrize(
    ("folder", "file", "code"),
    [
        ("extension", "en.js", "refused_language_chosen.fr"),
        ("extension", "fr.js", "refused_no_variant"),
        ("web", "fr.json", "refused_by_hand"),
        ("extension", "fr.js", "refused_headline_two_lines"),
    ],
)
def test_a_code_removed_from_one_dictionary_is_named(
    tmp_path: Path, folder: str, file: str, code: str
):
    copies = {"extension": tmp_path / "extension", "web": tmp_path / "web"}
    shutil.copytree(EXTENSION_LOCALES, copies["extension"])
    shutil.copytree(WEB_LOCALES, copies["web"])
    path = copies[folder] / file
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(x for x in lines if f'"message.{code}"' not in x), encoding="utf-8")

    named = f"{folder}/{file.split('.')[0]}: {code.replace('.fr', ':fr')}"
    assert _missing(MODULES, copies["extension"], copies["web"]) == [named]


def _uncoded() -> list[str]:
    """The reasons a title line is refused that have no code."""
    return [why for why in headline.HEADLINE_REFUSALS if why not in headline.HEADLINE_CODES]


def test_every_reason_a_title_line_is_refused_has_a_code():
    assert _uncoded() == []


def test_a_new_reason_with_no_code_is_named(monkeypatch: pytest.MonkeyPatch):
    reasons = (*headline.HEADLINE_REFUSALS, "holds an emoji")
    monkeypatch.setattr(headline, "HEADLINE_REFUSALS", reasons)

    assert _uncoded() == ["holds an emoji"]


def _nothing_but(engine: Engine) -> tuple[int, ...]:
    counts = [select(func.count()).select_from(model) for model in (Offer, Application, Label)]
    with Session(engine) as session:
        return tuple(session.scalar(count) or 0 for count in counts)


def _read(client: TestClient) -> Any:
    body = {"url": URL, "html": PAGE}
    return client.post("/api/browser/copilot/read-offer", json=body, headers=EXTENSION)


def _answers(*responses: Any) -> list[tuple[int, Any]]:
    return [(r.status_code, r.json()["detail"]) for r in responses]


@pytest.mark.parametrize(
    ("demo", "status", "code"), [(True, 403, "refused_demo"), (False, 503, "refused_watch_off")]
)
def test_the_demo_and_the_watch_off_refuse_the_start_and_the_scan_with_their_code(
    engine: Engine, data_dir: Path, demo: bool, status: int, code: str
):
    app = create_app(data_dir, frontend_dir=data_dir / "none", demo=demo, clock=lambda: NOON)
    before = _nothing_but(engine)

    with TestClient(app, base_url="http://127.0.0.1") as client:
        answers = _answers(copilot(client, url=URL), copilot(client, url=URL), _read(client))

    assert answers == [(status, code)] * 3
    assert _nothing_but(engine) == before


@pytest.mark.parametrize(
    ("values", "code"),
    [
        ({"by_hand_at": NOON}, "refused_by_hand"),
        ({"copilot_language": "en"}, "refused_language_chosen:en"),
    ],
)
def test_a_refused_start_answers_its_code_again_and_writes_nothing(
    engine: Engine, data_dir: Path, values: dict[str, Any], code: str
):
    application_id = copilot_application(engine, IDENTITY, None, state="drafted")
    with Session(engine) as session, session.begin():
        for name, value in values.items():
            setattr(session.get_one(Application, application_id), name, value)
    before = _nothing_but(engine)

    with filling_client(data_dir) as client:
        answers = _answers(copilot(client, url=URL), copilot(client, url=URL))

    assert answers == [(409, code)] * 2
    assert application_of(engine, application_id).copilot_at is None
    assert _nothing_but(engine) == before


def test_an_offer_added_meanwhile_is_refused_with_its_code_and_the_next_click_starts(
    engine: Engine, data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    known = copilot_apply.known

    def then_a_rival(*args: Any) -> Any:  # another writer commits the URL after the click's read
        read = known(*args)
        monkeypatch.setattr(copilot_apply, "known", known)
        with Session(engine) as session, session.begin():
            session.add(Offer(user_id=1, url=URL, title="Data engineer", company="Brightlake"))
        return read

    monkeypatch.setattr(copilot_apply, "known", then_a_rival)
    with filling_client(data_dir) as client:
        refused = copilot(client, url=URL)
        nothing = _nothing_but(engine)
        again = copilot(client, url=URL)

    assert _answers(refused) == [(409, "refused_added_meanwhile")]
    assert (nothing, again.status_code, _nothing_but(engine)[:2]) == ((1, 0, 0), 202, (1, 1))


def test_a_fill_again_click_while_the_application_is_filled_is_refused_with_its_code(
    engine: Engine, data_dir: Path
):
    application_id = copilot_application(engine, FIELDS, "fr", state="answers_checked")
    with Session(engine) as session, session.begin():
        session.get_one(Application, application_id).fill_error = "timeout"

    with filling_client(data_dir) as client:
        runner = cast(AgentRunner, cast(Any, client.app).state.watch.runner)
        with runner.lock(FORM_FILLER, application_id=application_id):
            answers = _answers(copilot(client, url=URL), copilot(client, url=URL))

    assert answers == [(409, "refused_filling")] * 2
    assert application_of(engine, application_id).fill_error == "timeout"


@pytest.mark.parametrize(
    ("language", "state", "code"),
    [(None, "filled", "refused_not_copilot"), ("fr", "dropped", "refused_dropped")],
)
def test_a_send_recorded_by_hand_is_refused_with_its_code_and_records_nothing(
    engine: Engine, data_dir: Path, language: str | None, state: str, code: str
):
    application_id = copilot_application(engine, FIELDS, language, state=state)
    path = f"/api/browser/copilot/{application_id}/sent-by-hand"

    with filling_client(data_dir) as client:
        answers = _answers(*(client.post(path, headers=EXTENSION) for _ in range(2)))

    assert answers == [(409, code)] * 2
    assert application_of(engine, application_id).state == state
    assert _nothing_but(engine)[2] == 0
