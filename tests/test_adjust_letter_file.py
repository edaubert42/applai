# pyright: reportPrivateUsage=false
"""On copilot past drafted, a letter the form takes as a file is adjusted too: its PDF is rendered
again and the page gets it (#1279). In the real app on a real database, its PDF printed by the
real Chromium; the models are mocked."""

import io
import json
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from answer_rewriting import (
    LETTER,
    NOT_JUDGED,
    answer_labels,
    lettered,
    paragraph,
    redrafted,
    rewrite_answer,
    stored_answer,
)
from chrome_filling import ADDRESS, filled_result, opens_its_tab
from chrome_reading import EXTENSION, Chrome, get_application
from code_filling import (
    ALL_HELD,
    FORM,
    NOON,
    PLANNED,
    code_fill_client,
    planned_application,
    post_form,
    read_field,
    report_fills,
)
from code_filling import engine as engine  # fixture
from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import Engine, event
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, AgentSpec, Usage
from applai.chrome.settings import STATE
from applai.database import hold_write_lock
from applai.form import form_filler
from applai.models import Application
from applai.orchestrator import Actor, ApplicationState, move
from applai.pipeline.review import review_in_background
from applai.texts.pdf.printing import print_pdf

FILED = [*PLANNED, read_field("Lettre de motivation", "file")]
OLD = " ".join(paragraph(2))  # the drafted letter's second paragraph, which the remark is on
NEW = [paragraph(n) for n in (4, 5, 6)]
PRINT = "applai.texts.letter.print_pdf"
LONG = [[" ".join(["anticonstitutionnellement" * 2] * 84) + "."]] * 3  # 252 words, over one page
NOTHING: dict[str, Any] = {"answer": "done", "actions": []}


def _drafted(name: str, *letters: list[list[str]]) -> list[AgentResult | Exception]:
    """Drafting's run writing a letter (cover_letter) or its versions (variants), then its
    judge's, which fails."""
    cited = [[[{"text": t, "facts": ["F3"]} for t in p] for p in letter] for letter in letters]
    alone: dict[str, Any] = {"answers": {}, "cover_letter": cited[0], "formal": False}
    output: dict[str, Any] = {"variants": cited} if name == "variants" else alone
    return [AgentResult(output=output, usage=Usage(model="claude-opus-5-5")), NOT_JUDGED]


class Meanwhile(Chrome):
    """The models; then, once set, runs as Drafting drafts."""

    then: Callable[[], object] | None = None

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting" and self.then is not None:
            self.then()
        return super().run(spec)


def _filled(
    client: TestClient, engine: Engine, fields: list[dict[str, Any]] = FILED, letter: int = 7
) -> int:
    """Northwind's form, its letter's field last, filled whole by code; Review runs and fails."""
    aid = planned_application(client, engine, fields)
    held = {i: o for i, o in ALL_HELD.items() if i < letter} | {letter: "held"}
    assert report_fills(client, aid, held).status_code == 204
    assert get_application(engine, aid).state == ApplicationState.FILLED
    return aid


def _path(tmp_path: Path, aid: int) -> Path:
    return tmp_path / "applications" / str(aid) / "cover_letter.pdf"


def _served(client: TestClient, aid: int) -> str:
    """The text of the letter's PDF as the form gets it, one page."""
    served = client.get(f"/api/applications/{aid}/files/cover_letter")
    assert served.status_code == 200, served.text
    [page] = PdfReader(io.BytesIO(served.content)).pages
    return " ".join(page.extract_text().split())


def _attached(client: TestClient, aid: int, fields: list[dict[str, Any]] = FILED) -> Any:
    """What the loop's next post attaches or fills: each action's field, kind and file."""
    actions = post_form(client, aid, fields).json()["actions"]
    return [(a["field"], a["kind"], a["value"].rpartition("/")[2]) for a in actions]


def _rewrite(client: TestClient, aid: int, **more: Any) -> Any:
    return rewrite_answer(client, aid, 7, OLD, "plus concret", **more)


def _variants(client: TestClient, engine: Engine, aid: int) -> str:
    return f"/api/applications/{aid}/answers/{stored_answer(engine, aid, 7).id}/variants"


@pytest.mark.parametrize("late", ["held", "not_held"])  # reported of the old file, once replaced
@pytest.mark.parametrize("only_passage", [False, True])
def test_a_rewritten_letter_is_rendered_again_with_no_lock_held_and_the_next_post_attaches_it_alone(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch, only_passage: bool, late: str
):
    new = redrafted(7, *paragraph(4)) if only_passage else _drafted("cover_letter", NEW)
    backend = Chrome(*lettered(), LookupError("review"), *new)
    stored = list[str]()

    def printing(*args: Any) -> Any:
        """The render, while another connection takes the write lock and reads the letter."""
        with Session(engine) as session, session.begin():
            hold_write_lock(session)
        stored.append(stored_answer(engine, aid, 7).text)
        return print_pdf(*args)

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        before, fields = stored_answer(engine, aid, 7).text, get_application(engine, aid)
        assert OLD in _served(client, aid)
        monkeypatch.setattr(PRINT, printing)
        rewrite = _rewrite(client, aid, only_passage=only_passage)
        report_fills(client, aid, {7: late})
        served, attached = _served(client, aid), _attached(client, aid)
        report_fills(client, aid, {7: "held"})
        after = post_form(client, aid, FILED)

    assert rewrite.status_code == 200, rewrite.text
    text = stored_answer(engine, aid, 7).text
    assert " ".join(paragraph(4)) in text and OLD not in text
    assert text in [answer["text"] for answer in rewrite.json()["answers"]]
    assert " ".join(paragraph(4)) in served and OLD not in served
    assert "Lyon, le 18 décembre 2026" in served
    assert stored == [before]
    assert attached == [(7, "attach", "cover_letter")]
    assert after.json() == NOTHING
    application = get_application(engine, aid)
    assert application.state == ApplicationState.FILLED
    assert application.filled_fields == fields.filled_fields  # the same file name
    assert stored_answer(engine, aid, 7).status == "accepted"


@pytest.mark.parametrize("turned", [False, True])  # the letter's page, before the form's last
def test_on_a_form_code_does_not_fill_the_letter_is_rendered_again_for_the_candidate_to_attach(
    tmp_path: Path, engine: Engine, turned: bool
):
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("cover_letter", NEW))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, aid)
            application.read_in_chrome_at = datetime.now(UTC)
            if turned:
                page = [read_field("Ville", "text") | {"page": 2}]
                application.form_fields = [*(application.form_fields or []), *page]
                application.fill_fields = [*(application.fill_fields or []), *page]
        rewrite = _rewrite(client, aid)
        served, attached = _served(client, aid), _attached(client, aid)

    assert rewrite.status_code == 200, rewrite.text
    assert " ".join(paragraph(4)) in served and OLD not in served
    assert stored_answer(engine, aid, 7).status == "accepted"
    assert attached == []


def _ask_again(client: TestClient, aid: int) -> None:
    assert client.post(f"/api/applications/{aid}/fill-again").status_code == 204


def _fill_again(
    engine: Engine, tmp_path: Path, aid: int, meanwhile: Callable[[], object] = lambda: None
) -> tuple[str, bool]:
    """The form_filler's run on a fill again, meanwhile before it ends: the letter it was given,
    and whether it was told that a file the page holds is its earlier fill's."""
    given, opens = list[str](), opens_its_tab(engine)

    def during(settings: Path) -> None:
        uploads = json.loads((settings.parent / STATE).read_text())["uploads"]
        [letter] = [path for path in uploads if "Lettre" in path]
        given.append(" ".join(PdfReader(letter).pages[0].extract_text().split()))
        opens(settings)
        meanwhile()

    filler = Chrome(filled_result(), LookupError("review"), during=during)
    runner = AgentRunner(filler)
    lock = runner.lock(form_filler.AGENT, application_id=aid)
    form_filler.fill_in_chrome(
        engine, tmp_path, runner, aid, ADDRESS, lock, lambda: NOON, review_in_background
    )
    [text] = given
    return text, "filled_before" in json.loads(filler.specs[0].input)


def test_a_letter_adjusted_while_a_fill_again_runs_is_uploaded_by_the_next_run_and_only_it_counts(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("cover_letter", NEW))
    new, rewrites = " ".join(paragraph(4)), list[int]()

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = datetime.now(UTC)
        url = {"url": get_application(engine, aid).form_url}

        def status() -> tuple[int, bool]:
            read = client.get("/api/browser/copilot", params=url, headers=EXTENSION).json()
            return read["fill_count"], read["filling_again"]

        _ask_again(client, aid)
        _fill_again(engine, tmp_path, aid)
        stored = status()
        _ask_again(client, aid)
        old = _fill_again(
            engine, tmp_path, aid, lambda: rewrites.append(_rewrite(client, aid).status_code)
        )
        overtaken = status()
        adjusted = _fill_again(engine, tmp_path, aid)
        filled = status()
        _ask_again(client, aid)
        unchanged = _fill_again(engine, tmp_path, aid)

    assert rewrites == [200]
    assert (OLD in old[0], new in old[0], old[1]) == (True, False, True)
    # The page holds the old letter: that run is no fill, and its ask stays.
    assert (stored, overtaken, filled) == ((2, False), (2, True), (3, False))
    # The page may still show the old file, under the same name: it is uploaded all the same.
    assert (new in adjusted[0], adjusted[1]) == (True, False)
    assert unchanged[1]


def test_a_letter_adjusted_as_a_fill_again_starts_is_never_taken_for_the_one_the_page_holds(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("cover_letter", NEW))
    rewrites = list[int]()

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).read_in_chrome_at = datetime.now(UTC)
        _ask_again(client, aid)
        _fill_again(engine, tmp_path, aid)
        _ask_again(client, aid)

        def adjust(_: Any) -> None:
            """Once the run has read the application, before it takes the files."""
            if not rewrites:
                rewrites.append(0)
                rewrites[0] = _rewrite(client, aid).status_code

        event.listen(engine, "rollback", adjust)
        try:
            letter, kept = _fill_again(engine, tmp_path, aid)
        finally:
            event.remove(engine, "rollback", adjust)

    assert rewrites == [200]
    assert " ".join(paragraph(4)) in letter
    assert not kept  # else the agent leaves the old letter in the page
    assert get_application(engine, aid).fill_count == 3


@pytest.mark.parametrize("together", [True, False])
def test_copilots_status_says_whether_the_cv_and_the_letter_share_a_field(
    tmp_path: Path, engine: Engine, together: bool
):
    with code_fill_client(tmp_path, Chrome(*lettered(), LookupError("review"))) as client:
        aid = _filled(client, engine)
        letter = {"field": 7, "label": "Fichiers", "kind": "attach", "value": "cover_letter"}
        cv = letter | {"value": "cv", "field": 7 if together else 3}
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).fill_plan = [cv, letter]
        url = {"url": get_application(engine, aid).form_url}
        read = client.get("/api/browser/copilot", params=url, headers=EXTENSION).json()

    assert read["letter_with_cv"] is together


def test_a_variant_picked_for_the_letter_is_rendered_and_attached(tmp_path: Path, engine: Engine):
    versions = [[paragraph(n), paragraph(5), paragraph(6)] for n in (4, 7, 8)]
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("variants", *versions))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        assert client.post(_variants(client, engine, aid), json={}).status_code == 200
        picked = client.post(f"{_variants(client, engine, aid)}/1")
        served, attached = _served(client, aid), _attached(client, aid)

    assert picked.status_code == 200, picked.text
    assert " ".join(paragraph(7)) in stored_answer(engine, aid, 7).text
    assert " ".join(paragraph(7)) in served and OLD not in served
    assert attached == [(7, "attach", "cover_letter")]


def _broken(monkeypatch: pytest.MonkeyPatch) -> None:
    """The next letter's print raises, as Chromium gone does; the one after is printed."""

    def crash(*_: Any) -> Any:
        monkeypatch.setattr(PRINT, print_pdf)
        raise RuntimeError("Target page, context or browser has been closed")

    monkeypatch.setattr(PRINT, crash)


@pytest.mark.parametrize(("failure", "why"), [("long", "pages"), ("crash", "RuntimeError")])
def test_a_letter_over_one_page_or_not_rendered_keeps_text_and_pdf_and_its_retry_succeeds(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch, failure: str, why: str
):
    first = _drafted("cover_letter", LONG if failure == "long" else NEW)[:1]  # never judged
    again = _drafted("cover_letter", NEW)
    backend = Chrome(*lettered(), LookupError("review"), *first, *again)

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        text, pdf = stored_answer(engine, aid, 7).text, _path(tmp_path, aid).read_bytes()
        if failure == "crash":
            _broken(monkeypatch)
        failed = _rewrite(client, aid)
        kept = (stored_answer(engine, aid, 7).text, _path(tmp_path, aid).read_bytes())
        error = client.get(f"/api/applications/{aid}/draft").json()["draft_error"]
        nothing, labels = post_form(client, aid, FILED), answer_labels(engine, aid)
        retried = _rewrite(client, aid)
        served, attached = _served(client, aid), _attached(client, aid)

    assert failed.status_code == 502
    assert failed.json()["detail"] == "refused_retry" and why in error
    assert kept == (text, pdf)
    assert (nothing.json(), labels) == (NOTHING, [])
    assert retried.status_code == 200, retried.text
    assert " ".join(paragraph(4)) in served
    assert attached == [(7, "attach", "cover_letter")]
    assert answer_labels(engine, aid) == [("remark", True, OLD, "plus concret")]
    assert get_application(engine, aid).draft_error is None


def test_a_pick_whose_render_fails_keeps_all_says_why_and_the_same_pick_again_succeeds(
    tmp_path: Path,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
):
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("variants", NEW, LONG, NEW))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        client.post(_variants(client, engine, aid), json={})
        text, pdf = stored_answer(engine, aid, 7).text, _path(tmp_path, aid).read_bytes()
        long = client.post(f"{_variants(client, engine, aid)}/1")
        _broken(monkeypatch)
        crashed = client.post(f"{_variants(client, engine, aid)}/0")
        kept = (stored_answer(engine, aid, 7).text, _path(tmp_path, aid).read_bytes())
        error, nothing = get_application(engine, aid).draft_error, post_form(client, aid, FILED)
        labels = answer_labels(engine, aid)
        picked = client.post(f"{_variants(client, engine, aid)}/0")
        attached = _attached(client, aid)

    assert (long.status_code, crashed.status_code) == (502, 502)
    assert (long.json()["detail"], crashed.json()["detail"]) == ("refused_retry",) * 2
    assert "pages" in caplog.text and "RuntimeError" in (error or "")
    assert kept == (text, pdf)
    assert (nothing.json(), labels) == (NOTHING, [])
    assert picked.status_code == 200, picked.text
    assert get_application(engine, aid).draft_error is None
    assert (len(answer_labels(engine, aid)), attached) == (1, [(7, "attach", "cover_letter")])


def test_a_letter_the_candidate_edits_while_a_variant_is_rendered_keeps_their_edit(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch
):
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("variants", NEW, NEW, NEW))

    def printing(*args: Any) -> Any:
        """The render, while the candidate reopens the answers and edits the letter."""
        letter = f"/api/applications/{aid}/draft/{stored_answer(engine, aid, 7).id}"
        assert client.post(f"/api/applications/{aid}/reopen-answers").status_code == 204
        edit = client.post(letter, json={"decision": "edit", "text": "Ma lettre."})
        assert edit.status_code == 200, edit.text
        return print_pdf(*args)

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        client.post(_variants(client, engine, aid), json={})
        pdf = _path(tmp_path, aid).read_bytes()
        monkeypatch.setattr(PRINT, printing)
        picked = client.post(f"{_variants(client, engine, aid)}/0")

    assert picked.status_code == 409, picked.text
    assert stored_answer(engine, aid, 7).edited_text == "Ma lettre."
    assert _path(tmp_path, aid).read_bytes() == pdf


@pytest.mark.parametrize("meanwhile", ["sent", "dropped", "planning", "turned"])
def test_sent_dropped_or_planned_while_the_letter_is_drafted_again_it_is_refused_the_pdf_unchanged(
    tmp_path: Path, engine: Engine, meanwhile: str
):
    planning = meanwhile == "planning"  # its first fill is not reported yet
    reviewed = [] if planning else [LookupError("review")]
    backend = Meanwhile(*lettered(), *reviewed, *_drafted("cover_letter", NEW))

    def moved() -> None:
        with Session(engine) as session, session.begin():
            application = session.get_one(Application, aid)
            if meanwhile == "turned":  # a Workday page joined: the letter's is behind
                page = [read_field("Ville", "text") | {"page": 2}]
                application.form_fields = [*(application.form_fields or []), *page]
                application.fill_fields = [*(application.fill_fields or []), *page]
            elif planning:
                application.fill_plan = application.fill_fields = None
            else:
                move(session, application, ApplicationState(meanwhile), Actor.CANDIDATE)

    with code_fill_client(tmp_path, backend) as client:
        aid = (planned_application if planning else _filled)(client, engine, FILED)
        text, pdf = stored_answer(engine, aid, 7).text, _path(tmp_path, aid).read_bytes()
        backend.then = moved
        refused = _rewrite(client, aid)

    assert refused.status_code == 502
    said = {"planning": "refused_planning", "turned": "refused_retry"}
    assert refused.json()["detail"] == said.get(meanwhile, "refused_texts_closed")
    assert stored_answer(engine, aid, 7).text == text
    assert _path(tmp_path, aid).read_bytes() == pdf
    assert answer_labels(engine, aid) == []


@pytest.mark.parametrize("reopened", ["before", "meanwhile"])
def test_a_letter_of_an_application_back_to_drafted_is_rewritten_with_no_pdf_written(
    tmp_path: Path, engine: Engine, reopened: str
):
    """Before, even one over a page is stored, as today: nothing is rendered; the plan will."""
    letter = LONG if reopened == "before" else NEW
    backend = Meanwhile(*lettered(), LookupError("review"), *_drafted("cover_letter", letter))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        _path(tmp_path, aid).unlink()

        def reopen() -> None:
            assert client.post(f"/api/applications/{aid}/reopen-answers").status_code == 204

        if reopened == "before":
            reopen()
        else:
            backend.then = reopen
        rewrite = _rewrite(client, aid)

    assert rewrite.status_code == 200, rewrite.text
    assert letter[0][0] in stored_answer(engine, aid, 7).text
    assert get_application(engine, aid).state == ApplicationState.DRAFTED
    assert not _path(tmp_path, aid).exists()


def test_a_letter_in_a_text_field_is_filled_as_text_and_no_pdf_is_rendered(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("cover_letter", LONG))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine, [*PLANNED, LETTER])
        rewrite = _rewrite(client, aid)
        fill = post_form(client, aid, [*PLANNED, LETTER])

    assert rewrite.status_code == 200, rewrite.text
    [action] = fill.json()["actions"]
    text = stored_answer(engine, aid, 7).text
    assert (action["field"], action["kind"], action["value"]) == (7, "fill", text)
    assert not _path(tmp_path, aid).exists()


def test_a_field_holding_the_cv_and_the_letter_is_given_both_again(tmp_path: Path, engine: Engine):
    fields = [f for f in FORM if f["type"] != "file"]
    fields.append(read_field("CV et lettre de motivation", "file") | {"multiple": True})
    first = lettered()
    assert isinstance(first[0], AgentResult)
    first[0].output["answers"] = {"4": first[0].output["answers"]["5"]}
    backend = Chrome(*first, LookupError("review"), *_drafted("cover_letter", NEW))

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine, fields, letter=5)
        rewrite = rewrite_answer(client, aid, 5, OLD, "plus concret")
        attached = _attached(client, aid, fields)

    assert rewrite.status_code == 200, rewrite.text
    assert attached == [(5, "attach", "cv"), (5, "attach", "cover_letter")]


@pytest.mark.parametrize("failure", ["store", "write"])
def test_a_letter_not_stored_or_not_written_leaves_the_old_text_and_pdf_together(
    tmp_path: Path, engine: Engine, failure: str
):
    again = _drafted("cover_letter", NEW)
    backend = Chrome(*lettered(), LookupError("review"), *_drafted("cover_letter", NEW), *again)

    def refuse(_: Any, __: Any, statement: str, *___: Any) -> None:
        if statement.startswith("INSERT INTO labels"):
            raise OSError("disk full")

    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine)
        text, path = stored_answer(engine, aid, 7).text, _path(tmp_path, aid)
        pdf, live = path.read_bytes(), client.app.state.engine  # type: ignore[attr-defined]
        blocked = path.with_name("cover_letter.pdf.tmp")
        if failure == "store":
            event.listen(live, "before_cursor_execute", refuse)
            with pytest.raises(OSError, match="disk full"):
                _rewrite(client, aid)
            event.remove(live, "before_cursor_execute", refuse)
        else:
            blocked.mkdir()  # the new PDF cannot be written there
            assert _rewrite(client, aid).status_code == 502
            blocked.rmdir()
        kept = (stored_answer(engine, aid, 7).text, path.read_bytes())
        error, nothing = get_application(engine, aid).draft_error, post_form(client, aid, FILED)
        retried = _rewrite(client, aid)
        served = _served(client, aid)

    assert kept == (text, pdf)
    assert error and nothing.json() == NOTHING
    assert retried.status_code == 200, retried.text
    assert " ".join(paragraph(4)) in served
    assert len(answer_labels(engine, aid)) == 1
