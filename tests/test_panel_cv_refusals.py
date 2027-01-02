"""The side panel's changes of the CV (title line kept or edited, intro) refuse with a code it
words, the technical sentence of a refusal with no code of its own in applAI's log (#1599). In the
real app on a real database, on a filled copilot application, with real renders."""

import logging
import re
import sqlite3
from contextlib import closing, nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import pytest
from cv_tailoring import BULLETS, INTRO, TITLE_46, WIDE, cv_change, drafted, tailored_cv
from cv_tailoring import data_dir as data_dir  # fixture
from demo_profile import write_profile_without_cv_sources
from pivoine_filling import filling_client
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session

from applai.agents import AgentRunner
from applai.models import Application, CvChange
from applai.orchestrator import Actor, ApplicationState, move

TAKEN = {"copilot_at": datetime(2026, 12, 19, 9), "copilot_tab_id": 7, "copilot_language": "fr"}
MINE = "Ingénieure data, je bâtis des pipelines sûrs pour la logistique."
ROUTES: dict[str, Any] = {  # what the panel posts, and its body
    "cv/headline/keep": None,
    "cv/headline": {"text": "Data lead"},
    "cv/intro": {"text": MINE},
}
TAILORED = tailored_cv(intro=INTRO, intro_facts=("F3",))
OVER_ONE_PAGE = tailored_cv(  # its accepted reword takes the CV over one page
    cv_change("reword", f"{BULLETS}[0]", text=" ".join(["données"] * 900) + ".", facts=("F3",))
)


@pytest.fixture
def engine(data_dir: Path, scanned_engine: Engine) -> Engine:
    """The CV tailoring tests' data directory, with today's scan done: no other run writes."""
    with (data_dir / "settings.yaml").open("a") as settings:  # scanned_engine wrote it again
        settings.write("cv_reword_bullets: true\n")
    return scanned_engine


def _filled(
    engine: Engine,
    data_dir: Path,
    result: Any = TAILORED,
    state: ApplicationState = ApplicationState.FILLED,
    contract: str = "CDI",
    **values: Any,
) -> int:
    """Example Labs's application, its CV tailored, taken by copilot, filled, or in state."""
    aid = drafted(
        engine, data_dir, result, title="Développeur IA", company="Example Labs", contract=contract
    )
    path = [ApplicationState.ANSWERS_CHECKED, ApplicationState.FILLED]
    if state == ApplicationState.DRAFTED:
        path = []
    elif state != ApplicationState.FILLED:
        path.append(state)
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, aid)
        for name, value in (TAKEN | values).items():
            setattr(application, name, value)
        for step in path:
            actor = Actor.FILLING if step == ApplicationState.FILLED else Actor.CANDIDATE
            move(session, application, step, actor)
        session.execute(update(CvChange).values(status="accepted"))
    directory = data_dir / "applications" / str(aid)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cv.pdf").write_bytes(b"%PDF-1.4 the CV attached before")
    return aid


def _stored(data_dir: Path) -> list[Any]:
    """Every row of the database, and every CV attached. Times are left out: an edit put back
    after a failed render moves its application's updated_at."""
    with closing(sqlite3.connect(data_dir / "applai.db")) as database:
        rows = [re.sub(r"'\d{4}-\d\d-\d\d [\d:.]+'", "a time", x) for x in database.iterdump()]
    return [rows, [p.read_bytes() for p in sorted(data_dir.glob("applications/*/cv.pdf"))]]


def _twice(data_dir: Path, aid: int, path: str, body: Any = None, held: str = "") -> list[Any]:
    """The status and detail of two clicks on path, while held's agent runs on the application."""
    sent = ROUTES[path] if body is None else body
    with filling_client(data_dir) as client:
        runner = cast(AgentRunner, cast(Any, client.app).state.watch.runner)
        with runner.lock(held, application_id=aid) if held else nullcontext():
            answered = [client.post(f"/api/applications/{aid}/{path}", json=sent) for _ in range(2)]
    return [(r.status_code, r.json()["detail"]) for r in answered]


@pytest.mark.parametrize(
    ("path", "agent"),
    [
        ("cv/headline/keep", "drafting"),
        ("cv/headline", "drafting"),
        ("cv/headline", "cv_tailoring"),
        ("cv/intro", "drafting"),
        ("cv/intro", "cv_tailoring"),
    ],
)
def test_a_click_while_a_run_holds_the_application_is_refused_with_its_code(
    engine: Engine, data_dir: Path, path: str, agent: str
):
    aid = _filled(engine, data_dir)
    before = _stored(data_dir)

    assert _twice(data_dir, aid, path, held=agent) == [(409, "refused_drafting")] * 2
    assert _stored(data_dir) == before


@pytest.mark.parametrize(
    "closed",
    [{"state": ApplicationState.SENT}, {"state": ApplicationState.DROPPED}, {"copilot_at": None}],
    ids=["sent", "dropped", "not-drafted"],
)
@pytest.mark.parametrize("path", ROUTES)
def test_an_application_no_longer_open_is_refused_with_its_code(
    engine: Engine, data_dir: Path, path: str, closed: dict[str, Any]
):
    aid = _filled(engine, data_dir, **closed)
    before = _stored(data_dir)

    assert _twice(data_dir, aid, path) == [(409, "refused_texts_closed")] * 2
    assert _stored(data_dir) == before


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("  ", "refused_headline_empty"),
        ("Stage - Développeur IA", "refused_headline_contract"),
        ("Développeur Example Labs", "refused_headline_company"),
        (TITLE_46, "refused_headline_long"),
        ("Data/ML lead", "refused_headline_two_forms"),
        ("IA Engineer", "refused_headline_ia"),
        (WIDE, "refused_headline_two_lines"),
    ],
)
def test_a_title_line_a_rule_refuses_answers_the_rules_code(
    engine: Engine, data_dir: Path, text: str, code: str
):
    aid = _filled(engine, data_dir, tailored_cv(photo="with"), contract="Stage")
    before = _stored(data_dir)

    assert _twice(data_dir, aid, "cv/headline", {"text": text}) == [(409, code)] * 2
    assert _stored(data_dir) == before


@pytest.mark.parametrize(
    ("text", "code"),
    [("  ", "refused_intro_empty"), (f"{MINE} " * 100, "refused_intro_long")],
    ids=["empty", "over-one-page"],
)
def test_an_empty_or_too_long_intro_is_refused_with_its_code(
    engine: Engine, data_dir: Path, text: str, code: str
):
    aid = _filled(engine, data_dir)
    before = _stored(data_dir)

    assert _twice(data_dir, aid, "cv/intro", {"text": text}) == [(409, code)] * 2
    assert _stored(data_dir) == before


@pytest.mark.parametrize(
    ("path", "case", "status", "said"),
    [
        ("cv/headline", "render", 409, "cv_over_one_page"),
        ("cv/intro", "render", 409, "cv_over_one_page"),
        ("cv/headline", "unchecked", 409, "could not be checked"),
        ("cv/intro", "not copilot", 409, "was not taken by copilot"),
        ("cv/intro", "no source", 409, "has no source"),
        ("cv/headline", "no profile", 500, "profile.yaml"),
        ("cv/headline/keep", "no application", 404, "no such application"),
        ("cv/headline", "no application", 404, "no such application"),
        ("cv/intro", "no application", 404, "no such application"),
    ],
)
def test_any_other_refusal_says_try_again_and_its_sentence_goes_to_the_log(
    engine: Engine,
    data_dir: Path,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    case: str,
    status: int,
    said: str,
):
    if case == "not copilot":
        aid = _filled(engine, data_dir, state=ApplicationState.DRAFTED, copilot_at=None)
    else:
        aid = _filled(engine, data_dir, OVER_ONE_PAGE if case == "render" else TAILORED)
    if case == "unchecked":

        def broken(*args: Any, **kwargs: Any) -> Any:
            raise OSError("renderer down")

        monkeypatch.setattr("applai.texts.cv_tailoring.render_cv", broken)
    if case == "no source":
        write_profile_without_cv_sources(data_dir)
    if case == "no profile":
        (data_dir / "profile.yaml").write_text("not a profile\n")
    before = _stored(data_dir)

    with caplog.at_level(logging.WARNING):
        answers = _twice(data_dir, 999 if case == "no application" else aid, path)

    assert answers == [(status, "refused_retry")] * 2
    assert said in caplog.text
    assert _stored(data_dir) == before
