"""The side panel's writes under /api/applications/ take the extension's Origin as well as applAI's
own page's; another site's or extension's is refused, and the extension's stays refused on every
other write there, what sends, authorizes, validates or drops first (#1379, ADR 0003). In the real
app on a real database, on a filled copilot application; the models are mocked."""

import re
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import redrafted
from cv_tailoring import data_dir as data_dir  # fixture
from fastapi.testclient import TestClient
from helpers import client_with
from pivoine_filling import ANSWER, EXTENSION, IDENTITY, QUESTION, answered_application
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import FakeBackend
from applai.models import Application, DraftAnswer

PANEL = Path(__file__).parents[1] / "extension" / "panel"
OWN_PAGE = {"Origin": "http://127.0.0.1"}
OTHERS = [{"Origin": "https://evil.example"}, {"Origin": "chrome-extension://" + "a" * 32}]
AGAIN = "Je veux prévoir les délais de livraison des prêts entre bibliothèques."
REMARK = {"answer_id": 1, "passage": ANSWER, "text": "plus court"}  # the one answer's id
VERSION = {"text": AGAIN, "sentences": [{"text": AGAIN, "facts": ["F3"]}], "judge_issues": None}
VARIED = {"variants": [[{"text": AGAIN, "facts": ["F3"]}]] * 3}
WRITES: dict[str, Any] = {  # what the panel posts, and its body
    "rewrite": {"remarks": [REMARK]},
    "questions": {"field": 6, "label": "Pourquoi les bibliothèques ?"},
    "answers/1/variants": {},
    "answers/1/variants/0": {},
    "cv/headline": {"text": "Ingénieure data"},
    "cv/headline/keep": None,
    "cv/intro": {"text": "Je bâtis des pipelines sûrs pour la logistique."},
}


@pytest.fixture
def engine(data_dir: Path, scanned_engine: Engine) -> Engine:
    """The CV tailoring tests' data directory, with today's scan done: no other run writes."""
    return scanned_engine


def _filled(engine: Engine, state: str = "filled") -> int:
    """A copilot application read and filled by code, its one answer with a variant to pick."""
    aid = answered_application(
        engine,
        [*IDENTITY, QUESTION],
        state,
        copilot_at=datetime(2026, 11, 20, 9),
        copilot_tab_id=7,
        copilot_language="fr",
        code_fill_reports={},
        fill_plan=[],
        review_problems=[],
    )
    with Session(engine) as session, session.begin():
        answer = session.scalars(select(DraftAnswer)).one()
        stored = {"run_id": answer.agent_run_id, "instruction": None, "versions": [VERSION]}
        session.get_one(Application, aid).answer_variants = {str(answer.id): stored}
    return aid


def _models(path: str) -> FakeBackend:
    drafting, judge = redrafted(6, AGAIN)
    if path.endswith("variants"):
        assert not isinstance(drafting, Exception)
        drafting = type(drafting)(output=VARIED, usage=drafting.usage)
    return FakeBackend([drafting, judge])


def _stored(data_dir: Path) -> list[str]:
    """Every row of the database."""
    with closing(sqlite3.connect(data_dir / "applai.db")) as database:
        return list(database.iterdump())


def _post(client: TestClient, aid: int, path: str, headers: dict[str, str]) -> Any:
    return client.post(f"/api/applications/{aid}/{path}", json=WRITES[path], headers=headers)


@pytest.mark.parametrize("sender", [EXTENSION, OWN_PAGE], ids=["extension", "own-page"])
@pytest.mark.parametrize("path", WRITES)
def test_the_panel_and_applais_own_page_write_on_each_path(
    engine: Engine, data_dir: Path, path: str, sender: dict[str, str]
):
    aid = _filled(engine)
    before = _stored(data_dir)

    with client_with(data_dir, _models(path)) as client:
        answered = _post(client, aid, path, sender)

    assert answered.status_code == (204 if path == "cv/headline/keep" else 200), answered.text
    assert _stored(data_dir) != before


@pytest.mark.parametrize("path", WRITES)
def test_another_extension_or_site_is_refused_on_each_path_and_nothing_is_written(
    engine: Engine, data_dir: Path, path: str
):
    aid, backend = _filled(engine), _models(path)
    before = _stored(data_dir)

    with client_with(data_dir, backend) as client:
        refused = [_post(client, aid, path, other) for other in OTHERS]

    detail = "Refused: extension_id in settings.yaml is not the id of what sent this."
    assert [(r.status_code, r.json()["detail"]) for r in refused] == [(403, detail)] * 2
    assert (_stored(data_dir), backend.specs) == (before, [])


@pytest.mark.parametrize(
    ("settings", "status", "said"),
    [
        ("", 403, "Refused: set extension_id in settings.yaml."),
        ("extension_id: short\n", 500, "extension_id must be the 32 letters Chrome shows"),
    ],
    ids=["no-id", "invalid-id"],
)
def test_without_a_valid_id_in_settings_the_panel_is_refused_and_told_what_to_set(
    engine: Engine, data_dir: Path, settings: str, status: int, said: str
):
    aid = _filled(engine)
    (data_dir / "settings.yaml").write_text(settings)
    before = _stored(data_dir)

    with client_with(data_dir) as client:
        refused = [_post(client, aid, path, EXTENSION) for path in WRITES]
        unchanged = _stored(data_dir) == before
        own = _post(client, aid, "cv/headline/keep", OWN_PAGE)

    assert [r.status_code for r in refused] == [status] * len(WRITES)
    assert all(said in r.json()["detail"] for r in refused)
    assert unchanged and own.status_code == 204


def _panel_posts() -> set[str]:
    """The paths under /api/ that extension/panel/*.js posts to, each `${…}` a number: the literal
    of each call( and post( but a read (a call( with a path alone), and what cv.js's post( adds to
    its own. A path given in another way fails here: this test must then learn to read it."""
    paths = set[str]()
    for file in PANEL.glob("*.js"):
        code = re.sub(r"^\s*//.*", "", file.read_text(), flags=re.M)
        read = re.findall(r"\bcall\(`(/api/[^`]*)`\)", code)
        posted = re.findall(r"\b(?:call|post)\(`(/api/[^`]*)`,", code)
        assert len(read) + len(posted) == code.count("/api/"), f"a path not read in {file.name}"
        assert not re.search(r"\bmethod\b", code), f"a fetch with a method in {file.name}"
        ends = re.findall(r'\bpost\(\w+, "([^"]*)"', code)
        assert len(ends) + len(re.findall(r"\bpost\(`", code)) == len(re.findall(r"\bpost\(", code))
        for path in posted:
            each = [path.replace("${path}", end) for end in ends] if "${path}" in path else [path]
            paths |= {re.sub(r"\$\{[^}]*\}", "999999", one) for one in each}
    return paths


def test_every_path_the_panels_code_posts_to_is_answered_by_its_route(data_dir: Path):
    posts = _panel_posts()
    assert {re.sub(r"\d+", "N", path.split("/", 4)[4]) for path in posts} >= {
        re.sub(r"\d+", "N", path) for path in WRITES
    }

    with client_with(data_dir) as client:
        answers = {p: client.post(p, json={}, headers=EXTENSION) for p in posts}
        plain = {p: client.post(p, json={}) for p in posts}  # no Origin: the route's own check

    assert {p: (a.status_code, a.text) for p, a in answers.items()} == {
        p: (a.status_code, a.text) for p, a in plain.items()
    }
    assert not [p for p, a in answers.items() if a.status_code in (403, 405)]


@pytest.mark.parametrize(
    ("path", "state", "body"),
    [
        ("authorize-send", "validated", None),
        ("validate-and-authorize", "form_checked", {"state": "form_checked"}),
        ("form-checked", "reviewed", None),
        ("validate", "form_checked", None),
        ("sent", "validated", None),
        ("sent-outside", "filled", None),
        ("drop", "filled", {"reasons": ["offer_closed"]}),
        ("cv/photo", "filled", None),  # the CV's other writes, which the panel never makes
        ("cv/changes/1", "filled", None),
    ],
)
def test_the_extension_is_refused_on_what_the_panel_never_writes_and_nothing_moves(
    engine: Engine, data_dir: Path, path: str, state: str, body: dict[str, Any] | None
):
    aid = _filled(engine, state)
    before, url = _stored(data_dir), f"/api/applications/{aid}/{path}"

    with client_with(data_dir) as client:
        refused = client.post(url, json=body, headers=EXTENSION)
        unchanged = _stored(data_dir) == before
        own = client.post(url, json=body, headers=OWN_PAGE)

    assert (refused.status_code, unchanged) == (403, True)
    assert refused.json()["detail"] == "Refused: sent by another site."
    assert own.status_code == (422 if path.startswith("cv/") else 204), own.text
