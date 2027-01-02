"""On copilot the candidate edits the CV's intro: their own words, citing no fact, stored as the
intro change's edited text and cv.pdf rendered again past drafted; a CV it takes over one page, or
a failed render, keeps the old intro and PDF (#1236). Real SQLite, migrations, app and renders.

Paths covered: a first edit, the same edit again, a refused edit, a failed render then a retry,
two overlapping edits, a CV source changed since, Drafting's or CV tailoring's lock held by
another run, an edit while « Rouvrir » tailors the CV again, the title line edited before and
after, a sent application, one taken outside copilot, a CV with no source."""

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from cv_tailoring import BULLETS, CONTRACT_INTRO, INTRO, cv_change, drafted, flat_text, tailored_cv
from cv_tailoring import data_dir as data_dir  # fixture
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from helpers import offline_client
from pivoine_filling import NOON, filling_client
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.models import Application, CvChange, Label, Offer
from applai.orchestrator import Actor, ApplicationState, move
from applai.text import word_diff
from applai.texts.gate.cv import CV_LEVEL
from applai.watch.scan import Watch

MINE = (
    "Ingénieure data, je bâtis des pipelines sûrs pour la logistique. Je cherche un poste à Lyon."
)
LONG = " ".join(["Ingénieure data, je bâtis des pipelines sûrs pour la logistique."] * 100)
OLD_PDF = b"%PDF-1.4 the CV attached before"
TAKEN = {"copilot_at": datetime(2026, 12, 21, 9), "copilot_tab_id": 7, "copilot_language": "fr"}
AGENTS_INTRO = tailored_cv(intro=INTRO, intro_facts=("F3",))


def _copilot(engine: Engine, data_dir: Path, *results: Any, state: str = "filled") -> int:
    """Example Labs's application tailored by results (none: its tailoring failed), taken by
    copilot, in state, its changes accepted and its cv.pdf already attached."""
    aid = drafted(engine, data_dir, *results, title="Développeur IA", company="Example Labs")
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, aid)
        for name, value in TAKEN.items():
            setattr(application, name, value)
        move(session, application, ApplicationState.ANSWERS_CHECKED, Actor.CANDIDATE)
        if state != "answers_checked":
            move(session, application, ApplicationState.FILLED, Actor.FILLING)
        session.execute(update(CvChange).values(status="accepted"))
    directory = data_dir / "applications" / str(aid)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "cv.pdf").write_bytes(OLD_PDF)
    return aid


def _edit(client: Any, aid: int, text: str) -> Any:
    return client.post(f"/api/applications/{aid}/cv/intro", json={"text": text})


def _pdf(data_dir: Path, aid: int) -> bytes:
    return (data_dir / "applications" / str(aid) / "cv.pdf").read_bytes()


def _intro(engine: Engine, aid: int) -> tuple[list[tuple[str, str | None]], list[Any]]:
    """The application's intro changes, status and edited text, and its CV labels' diffs."""
    with Session(engine) as session:
        changes = select(CvChange).where(CvChange.application_id == aid, CvChange.op == "intro")
        labels = select(Label.diff).where(Label.application_id == aid, Label.level == CV_LEVEL)
        return [(c.status, c.edited_text) for c in session.scalars(changes)], list(
            session.scalars(labels.order_by(Label.id))
        )


def _status(client: Any, engine: Engine, aid: int) -> Any:
    with Session(engine) as session:
        url = session.get_one(Offer, session.get_one(Application, aid).offer_id).url
    return client.get("/api/browser/copilot", params={"url": url}).json()


@pytest.mark.parametrize(
    ("results", "before"),
    [((AGENTS_INTRO,), INTRO), ((tailored_cv(),), CONTRACT_INTRO), ((), CONTRACT_INTRO)],
)
def test_an_intro_posted_on_a_filled_copilot_application_is_rendered_shown_and_labeled(
    engine: Engine, data_dir: Path, results: tuple[Any, ...], before: str
):
    aid = _copilot(engine, data_dir, *results)

    with filling_client(data_dir) as client:
        shown = _status(client, engine, aid)["cv_intro"]
        edited = _edit(client, aid, MINE)
        assert edited.status_code == 200, edited.text
        assert _status(client, engine, aid)["cv_intro"] == MINE

    assert shown == before
    assert _intro(engine, aid) == ([("edited", MINE)], [word_diff(before, MINE)])
    assert MINE in flat_text(_pdf(data_dir, aid)) and before not in flat_text(_pdf(data_dir, aid))


def test_the_same_intro_posted_again_adds_no_label_and_renders_nothing(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, AGENTS_INTRO)

    with filling_client(data_dir) as client:
        assert _edit(client, aid, MINE).status_code == 200
        (data_dir / "applications" / str(aid) / "cv.pdf").write_bytes(OLD_PDF)
        again = _edit(client, aid, f" {MINE} ")

    assert again.status_code == 200, again.text
    assert _intro(engine, aid) == ([("edited", MINE)], [word_diff(INTRO, MINE)])
    assert _pdf(data_dir, aid) == OLD_PDF


@pytest.mark.parametrize(("text", "said"), [("  ", "empty"), (LONG, "long")])
def test_an_empty_intro_or_one_taking_the_cv_over_one_page_is_a_409_and_nothing_changes(
    engine: Engine, data_dir: Path, text: str, said: str
):
    aid = _copilot(engine, data_dir, AGENTS_INTRO)

    with filling_client(data_dir) as client:
        refused = _edit(client, aid, text)
        assert _status(client, engine, aid)["cv_intro"] == INTRO

    assert (refused.status_code, refused.json()["detail"]) == (409, f"refused_intro_{said}")
    assert _intro(engine, aid) == ([("accepted", None)], [])
    assert _pdf(data_dir, aid) == OLD_PDF


def test_an_intro_whose_cv_source_changed_since_is_refused_never_left_out(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, AGENTS_INTRO)
    source = data_dir / "cv" / "cv_fr.yaml"
    source.write_text(source.read_text().replace("data depuis six ans", "data depuis sept ans"))

    with filling_client(data_dir) as client:
        refused = _edit(client, aid, MINE)

    assert (refused.status_code, refused.json()["detail"]) == (409, "refused_retry")
    assert _intro(engine, aid) == ([("accepted", None)], [])
    assert _pdf(data_dir, aid) == OLD_PDF


def test_a_failed_render_puts_the_intro_back_and_a_retry_renders_once(
    engine: Engine, data_dir: Path
):
    words = " ".join(["données"] * 900) + "."
    reword = cv_change("reword", f"{BULLETS}[0]", text=words, facts=("F3",))
    aid = _copilot(engine, data_dir, tailored_cv(reword))  # the reword: over one page

    with filling_client(data_dir) as client:
        failed = _edit(client, aid, MINE)
        assert (failed.status_code, failed.json()["detail"]) == (409, "refused_retry")
        assert _intro(engine, aid) == ([], []) and _pdf(data_dir, aid) == OLD_PDF
        assert _status(client, engine, aid)["cv_intro"] == CONTRACT_INTRO
        with Session(engine) as session, session.begin():  # the candidate rejects the reword
            session.execute(update(CvChange).values(status="rejected"))
        again = _edit(client, aid, MINE)

    assert again.status_code == 200, again.text
    assert _intro(engine, aid) == ([("edited", MINE)], [word_diff(CONTRACT_INTRO, MINE)])
    assert MINE in flat_text(_pdf(data_dir, aid))


@pytest.mark.parametrize("agent", ["drafting", "cv_tailoring"])
def test_an_edit_while_another_run_holds_the_application_is_refused(
    engine: Engine, data_dir: Path, agent: str
):
    aid = _copilot(engine, data_dir, AGENTS_INTRO)

    with filling_client(data_dir) as client:
        with client.app.state.watch.runner.lock(agent, application_id=aid):  # type: ignore[attr-defined]
            refused = _edit(client, aid, MINE)
        assert refused.status_code == 409
        assert _intro(engine, aid) == ([("accepted", None)], []) and _pdf(data_dir, aid) == OLD_PDF
        assert _edit(client, aid, MINE).status_code == 200  # once it is free

    assert _intro(engine, aid)[0] == [("edited", MINE)]


def test_an_intro_posted_while_reopening_tailors_the_cv_is_refused_then_kept_with_its_tailoring(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir)  # its tailoring failed: « Rouvrir » tailors it again
    hold = threading.Event()
    agents = tailored_cv(headline="Développeur IA", intro=INTRO, intro_facts=("F3",))
    backend = FakeBackend([agents], hold)
    watch = Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch, clock=lambda: NOON)

    with TestClient(app, base_url="http://127.0.0.1") as client, ThreadPoolExecutor(1) as pool:
        reopened = pool.submit(client.post, f"/api/applications/{aid}/reopen-answers")
        try:
            assert backend.started.wait(10)
            refused = _edit(client, aid, MINE)
        finally:
            hold.set()
        assert reopened.result(30).status_code == 204
        refused_left = _intro(engine, aid)
        edited = _edit(client, aid, MINE)
        status = _status(client, engine, aid)

    assert (refused.status_code, refused.json()["detail"]) == (409, "refused_drafting")
    assert refused_left == ([("pending", None)], [])  # the reopened tailoring's, no label
    assert edited.status_code == 200, edited.text
    assert (status["state"], status["cv_intro"], status["cv_title_line"]) == (
        "drafted",
        MINE,
        "Développeur IA",
    )
    assert _intro(engine, aid)[0] == [("edited", MINE)]


def test_the_title_line_and_the_intro_edited_one_after_the_other_keep_each_other(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, AGENTS_INTRO)

    with filling_client(data_dir) as client:
        assert _edit(client, aid, MINE).status_code == 200
        headline = client.post(f"/api/applications/{aid}/cv/headline", json={"text": "Expert IA"})
        assert headline.status_code == 200, headline.text
        first = flat_text(_pdf(data_dir, aid))
        assert _edit(client, aid, CONTRACT_INTRO).status_code == 200
        second = flat_text(_pdf(data_dir, aid))

    assert MINE in first and "Expert IA" in first
    assert CONTRACT_INTRO in second and "Expert IA" in second and MINE not in second


def test_two_overlapping_edits_render_one_at_a_time_the_last_stored_one_in_the_pdf(
    engine: Engine, data_dir: Path
):
    aid = _copilot(engine, data_dir, AGENTS_INTRO)
    start = threading.Barrier(2)
    texts = (MINE, MINE.replace("Lyon", "Nantes"))

    with filling_client(data_dir) as client:

        def edit(text: str) -> int:
            start.wait(5)
            return _edit(client, aid, text).status_code

        with ThreadPoolExecutor(2) as pool:
            codes = sorted(pool.map(edit, texts))

    [(status, text)], labels = _intro(engine, aid)
    assert codes in ([200, 200], [200, 409]) and len(labels) == codes.count(200)
    assert status == "edited" and text in texts and text in flat_text(_pdf(data_dir, aid))


@pytest.mark.parametrize("case", ["sent", "outside copilot", "no CV source"])
def test_a_sent_application_one_outside_copilot_or_a_cv_with_no_source_is_refused(
    engine: Engine, data_dir: Path, case: str
):
    aid = _copilot(engine, data_dir, AGENTS_INTRO)
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, aid)
        if case == "sent":
            move(session, application, ApplicationState.SENT, Actor.CANDIDATE)
        if case == "outside copilot":
            application.copilot_at = None
    if case == "no CV source":
        write_profile_without_cv_sources(data_dir)

    with filling_client(data_dir) as client:
        refused = _edit(client, aid, MINE)
        shown = _status(client, engine, aid)["cv_intro"]

    assert refused.status_code == 409, refused.text
    assert _intro(engine, aid) == ([("accepted", None)], []) and _pdf(data_dir, aid) == OLD_PDF
    assert shown == (None if case == "no CV source" else INTRO)


def test_an_intro_over_one_page_on_a_drafted_application_is_a_409_and_nothing_is_stored(
    engine: Engine, data_dir: Path
):
    aid = drafted(engine, data_dir, AGENTS_INTRO, title="Développeur IA", company="Example Labs")
    with Session(engine) as session, session.begin():
        for name, value in TAKEN.items():
            setattr(session.get_one(Application, aid), name, value)

    with filling_client(data_dir) as client:
        refused = _edit(client, aid, LONG)

    assert (refused.status_code, refused.json()["detail"]) == (409, "refused_intro_long")
    assert _intro(engine, aid)[1] == []
    assert all(edited is None for _, edited in _intro(engine, aid)[0])
