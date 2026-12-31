"""An unfinished application given another tab goes on from its step there, and fills everything
again: what the old tab held no longer counts (#1536, ADR 0028). The real app, SQLite and
migrations, through the extension's click; the models are mocked.

Paths of the values a new tab sets or clears: the click again, two at once, a report of the old tab
at the same moment, the old tab closed after, a failed fill, a takeover, a send not confirmed, a
fill already asked again, the form_filler at work."""

from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from answer_rewriting import WHY, redrafted, rewrite_answer, stored_answer
from chrome_filling import opens_its_tab
from chrome_reading import EXTENSION, Chrome, get_application
from code_filling import (
    ALL_HELD,
    FORM,
    IDENTITY,
    IDENTITY_HELD,
    NO_FORM,
    NOON,
    OTHER_TAB,
    PAGE,
    PLANNED,
    TAB,
    URL,
    WHEN_TEXT,
    WHY_TEXT,
    agent_names,
    code_fill_client,
    drafted_answers,
    fill_actions,
    filler_inputs,
    overlapping_calls,
    planned_application,
    post_form,
    read_field,
    read_locks,
    report_fills,
    start_code_fill,
    state_moves,
)
from code_filling import engine as engine  # fixture
from copilot_sending import copilot_post
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect
from sqlalchemy.orm import Session
from workday_pages import APPLY, JOB, post_workday_page, start_workday

from applai.agents import AgentError, AgentResult, FailureKind, Usage
from applai.apply import copilot
from applai.form.fill_queue import FORM_FILLER
from applai.models import Application, Offer
from applai.orchestrator import Actor, move
from applai.texts import form_reader

AT = NOON.replace(tzinfo=None)
CV_URL = "/api/applications/{}/files/cv"
AGENTS = {
    "copilot_at": None,
    "copilot_tab_id": None,
    "copilot_language": None,
    "read_in_chrome_at": AT,
    "code_fill_reports": None,
}
GATE = ("drafted", "answers_checked", "copilot")
BACK = ("filled", "candidate")


def _click(client: TestClient, tab: int = OTHER_TAB, url: str = URL) -> Any:
    body = {"url": url, "html": PAGE, "tab_id": tab, "language": "fr", "photo": "auto"}
    return client.post("/api/browser/copilot", json=body | {"code_fill": True}, headers=EXTENSION)


def _clicked(client: TestClient, tab: int = OTHER_TAB, url: str = URL) -> None:
    clicked = _click(client, tab, url)
    assert clicked.status_code == 202, clicked.text


def _answers(refused: list[Any]) -> list[tuple[int, Any]]:
    return [(answer.status_code, answer.json()["detail"]) for answer in refused]


def _set(engine: Engine, aid: int, **columns: Any) -> None:
    with Session(engine) as session, session.begin():
        for name, value in columns.items():
            setattr(session.get_one(Application, aid), name, value)


def _row(engine: Engine, aid: int) -> dict[str, Any]:
    app = get_application(engine, aid)
    return {c.key: getattr(app, c.key) for c in inspect(Application).column_attrs}


def _filled(client: TestClient, engine: Engine, state: str = "filled", **columns: Any) -> int:
    """Northwind's form filled by code in TAB, then reviewed and checked up to state."""
    aid = planned_application(client, engine)
    assert report_fills(client, aid, ALL_HELD).status_code == 204
    steps = [("reviewed", Actor.REVIEW), ("form_checked", Actor.CANDIDATE)]
    steps += [("validated", Actor.CANDIDATE)]
    names = ["filled", *(name for name, _ in steps)]
    with Session(engine) as session, session.begin():
        for name, actor in steps[: names.index(state)]:
            move(session, session.get_one(Application, aid), name, actor)
    _set(engine, aid, **columns)
    return aid


def _refill() -> AgentResult:
    texts = {0: "Jeanne", 5: WHY_TEXT, 6: WHEN_TEXT}
    fields = [{"field": i, "value": v, "file": None, "unfilled": None} for i, v in texts.items()]
    return AgentResult(
        output={"fields": fields, "error": None, "unread_fields": []},
        usage=Usage(model="claude-sonnet-5-6"),
    )


def _everything(aid: int) -> list[tuple[int, str, str | list[str]]]:
    return [
        *IDENTITY,
        (4, "CV", CV_URL.format(aid)),
        (5, PLANNED[5]["label"], WHY_TEXT),
        (6, PLANNED[6]["label"], WHEN_TEXT),
    ]


def test_a_created_application_starts_afresh_its_step_followed_and_google_clicked_once_there(
    tmp_path: Path, engine: Engine
):
    step = {"url": URL, "apply_href": f"{URL}/apply"}
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        old = {
            "form_agent_error": "form_agent_timeout",
            "form_agent_reason": "Rien.",
            "fill_error": "fill_tab_left",
            "fill_failed_at": AT,
            "form_url": URL,
        }
        at = {"copilot_step_at": AT, "copilot_google_at": AT, "copilot_sign_in_at": AT}
        _set(engine, aid, **old, **at)
        _clicked(client)
        row = _row(engine, aid)
        google = post_form(client, aid, [], OTHER_TAB, google_sign_in=True).json()["answer"]
        path = f"/api/browser/code-fills/{aid}/google"
        clicks = [
            client.post(path, json={"tab_id": OTHER_TAB}, headers=EXTENSION).status_code
            for _ in range(2)
        ]
        reads = [post_form(client, aid, NO_FORM, OTHER_TAB, **step).json() for _ in range(2)]

    assert (row["state"], row["copilot_tab_id"]) == ("created", OTHER_TAB)
    cleared = [name for name in (*old, *at) if name != "form_url"]
    assert [row[name] for name in cleared] == [None] * len(cleared)
    assert (google, clicks) == ("google", [204, 409])
    assert [read["answer"] for read in reads] == ["follow", "agent"]


@pytest.mark.parametrize("failed", [False, True])
def test_drafting_goes_on_or_starts_again_if_it_failed_then_code_fills_the_new_tab(
    tmp_path: Path, engine: Engine, failed: bool
):
    timeout = AgentError("drafting", FailureKind.TIMEOUT)
    with code_fill_client(tmp_path, Chrome(timeout, *drafted_answers())) as client:
        aid = start_code_fill(client)
        assert fill_actions(post_form(client, aid, PLANNED)) == IDENTITY
        assert report_fills(client, aid, IDENTITY_HELD).status_code == 204
        assert get_application(engine, aid).draft_error is not None
        if not failed:  # as while Drafting runs
            _set(engine, aid, draft_error=None)
        _clicked(client)
        shown = fill_actions(post_form(client, aid, PLANNED, OTHER_TAB))
        runs = agent_names(cast(Any, client.app).state.watch.runner.backend)

    again = ["drafting", "drafting_judge"] if failed else []
    assert runs == ["drafting", *again]
    assert shown == (_everything(aid) if failed else IDENTITY)
    state = "answers_checked" if failed else "form_captured"
    assert get_application(engine, aid).state == state


def test_a_drafted_application_the_agents_prepared_passes_its_gate_and_is_filled_there(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*drafted_answers(), _refill(), during=opens_its_tab(engine))
    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        with Session(engine) as session, session.begin():
            move(session, session.get_one(Application, aid), "drafted", Actor.CANDIDATE)
        _set(engine, aid, fill_plan=None, fill_fields=None, fast_apply_at=AT, **AGENTS)
        _clicked(client)
        row = _row(engine, aid)
        read_locks(client)

    assert (row["state"], len(row["fill_plan"])) == ("answers_checked", len(PLANNED))
    assert (row["fast_apply_stopped"], row["send_authorized_at"]) == ("taken_over", None)
    assert state_moves(engine, aid).count(GATE) == 2  # its first draft's, then the click's
    [sent] = filler_inputs(backend)  # a form the form_reader read stays the form_filler's
    assert (sent["tab_id"], len(sent["actions"])) == (OTHER_TAB, len(PLANNED))


@pytest.mark.parametrize(
    "columns",
    [
        {},
        {"fill_error": "timeout", "fill_plan": None, "fill_fields": None},
        {"fill_error": "fill_lock_failed", "copilot_tab_id": None, "lock_tab": None},
        {"copilot_taken_over_at": AT},
    ],
)
def test_a_form_code_read_is_filled_again_whole_by_code_in_the_new_tab(
    tmp_path: Path, engine: Engine, columns: dict[str, Any]
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = planned_application(client, engine)
        assert report_fills(client, aid, IDENTITY_HELD | {4: "not_held"}).status_code == 204
        _set(engine, aid, copilot_send_unconfirmed_at=AT, **columns)
        _clicked(client)
        lost = post_form(client, aid, PLANNED).status_code
        row = _row(engine, aid)
        [lock] = client.get("/api/browser/locks", headers=EXTENSION).json()
        closed = client.post(
            f"/api/browser/locks/{aid}/failure", json={"tab_id": TAB}, headers=EXTENSION
        ).status_code
        shown = fill_actions(post_form(client, aid, PLANNED, OTHER_TAB))
        assert report_fills(client, aid, ALL_HELD, OTHER_TAB).status_code == 204
        runs = agent_names(cast(Any, client.app).state.watch.runner.backend)

    assert (row["state"], row["fill_error"], row["code_fill_reports"]) == (GATE[1], None, {})
    assert (lost, closed, lock["tab_id"]) == (409, 409, OTHER_TAB)  # the old tab says no more
    assert shown == _everything(aid)
    after = _row(engine, aid)
    assert (after["state"], after["fill_error"], FORM_FILLER in runs) == ("filled", None, False)
    assert after["copilot_send_unconfirmed_at"] == AT


def test_an_edit_saved_after_finishing_by_hand_is_typed_again_by_code(
    tmp_path: Path, engine: Engine
):
    saved = [{"fields": [{"label": "Nom", "value": "Dupont-Martin"}]}]
    failed = {"fill_error": "timeout", "copilot_by_hand_at": AT, "copilot_saved": saved}
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = planned_application(client, engine)
        _set(engine, aid, **failed)
        _clicked(client)
        shown = fill_actions(post_form(client, aid, PLANNED, OTHER_TAB))
        report_fills(client, aid, ALL_HELD, OTHER_TAB)

    assert shown[1] == (1, "Nom", "Dupont-Martin")
    app = get_application(engine, aid)
    assert (app.copilot_by_hand_at, app.state) == (None, "filled")
    assert (app.filled_fields or [])[1]["value"] == "Dupont"  # the edit stays a correction


@pytest.mark.parametrize("given", [TAB, OTHER_TAB])
def test_a_save_before_the_next_post_never_types_the_old_text_over_a_rewritten_one(
    tmp_path: Path, engine: Engine, given: int
):
    new = "Northwind relie 120 entrepôts."
    backend = Chrome(*drafted_answers(), LookupError("review"), *redrafted(5, new))
    page = {"fields": [{"label": WHY[1], "value": WHY_TEXT}]}
    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine)
        _set(engine, aid, copilot_saved=[page])
        if given != TAB:
            _clicked(client, given)
        assert report_fills(client, aid, ALL_HELD, given).status_code == 204
        assert rewrite_answer(client, aid, 5, "120 entrepôts", "nomme").status_code == 200
        assert copilot_post(client, aid, "saved", page) == 204
        shown = fill_actions(post_form(client, aid, PLANNED, given))

    assert shown == [(*WHY, new)]


@pytest.mark.parametrize("plan", [{}, {"fill_plan": None, "fill_fields": None}])
@pytest.mark.parametrize("first", [WHY_TEXT, "", None])
@pytest.mark.parametrize("typed", [None, "Je connais Northwind depuis trois ans."])
@pytest.mark.parametrize("picked", [False, True])
def test_an_answer_rewritten_before_the_new_tab_wins_there_over_the_old_text_saved_again(
    tmp_path: Path,
    engine: Engine,
    plan: dict[str, Any],
    first: str | None,
    typed: str | None,
    picked: bool,
):
    """Its fill, or its plan, failed and finished by hand, the draft copied into the page before
    its first save or after; a text typed since is their last word, the old one put back too."""
    new = "Northwind relie 120 entrepôts."
    adjusted = redrafted(5, new)
    if picked:
        output = {"variants": [[{"text": f"{new[:-1]}{n}.", "facts": ["F3"]}] for n in ("", 1, 2)]}
        adjusted[0] = AgentResult(output=output, usage=Usage(model="claude-opus-5-5"))
    with code_fill_client(tmp_path, Chrome(*drafted_answers(), *adjusted)) as client:
        aid = planned_application(client, engine)
        _set(engine, aid, fill_error="timeout", copilot_by_hand_at=AT, **plan)

        def save(text: str) -> None:
            fields = [{"label": "Nom", "value": "Dupont"}, {"label": WHY[1], "value": text}]
            assert copilot_post(client, aid, "saved", {"fields": fields}) == 204

        if first is not None:
            save(first)
        if picked:
            url = f"/api/applications/{aid}/answers/{stored_answer(engine, aid, 5).id}/variants"
            assert client.post(url, json={}).status_code == 200
            assert client.post(f"{url}/0").status_code == 200
        else:
            assert rewrite_answer(client, aid, 5, "120 entrepôts", "nomme").status_code == 200
        for text in [WHY_TEXT, WHY_TEXT, *([typed, WHY_TEXT] if typed else [])]:
            save(text)
        _clicked(client)
        shown = fill_actions(post_form(client, aid, PLANNED, OTHER_TAB))

    assert shown[1] == (1, "Nom", "Dupont")
    assert shown[5] == (*WHY, WHY_TEXT if typed else new)


LATER, SECOND = "Je connais Northwind depuis quatre ans.", "En avril 2027."


@pytest.mark.parametrize("name", [[], ["Dupont"]])
@pytest.mark.parametrize("since", [[], [LATER], [LATER, WHEN_TEXT], [LATER, SECOND]])
def test_rewriting_the_second_of_two_boxes_alike_keeps_what_the_page_saves(
    tmp_path: Path, engine: Engine, name: list[str], since: list[str]
):
    """Both have one label, the plan failed, and the page saved first shows the first alone; it is
    saved again since, the second box shown too with its old text or one typed there."""
    new, edit = "En mars 2027.", "Je connais Northwind depuis trois ans."
    form = [field | {"label": WHY[1]} if i == 6 else field for i, field in enumerate(PLANNED)]

    with code_fill_client(tmp_path, Chrome(*drafted_answers(), *redrafted(6, new))) as client:
        aid = planned_application(client, engine)
        failed = {"fill_error": "timeout", "fill_plan": None, "fill_fields": None}
        _set(engine, aid, form_fields=form, copilot_by_hand_at=AT, **failed)

        def save(texts: list[str]) -> None:
            boxes = [("Nom", text) for text in name] + [(WHY[1], text) for text in texts]
            fields = [{"label": label, "value": text} for label, text in boxes]
            assert copilot_post(client, aid, "saved", {"fields": fields}) == 204

        save([edit])
        assert rewrite_answer(client, aid, 6, WHEN_TEXT, "nomme").status_code == 200
        if since:
            save(since)
        _clicked(client)
        shown = fill_actions(post_form(client, aid, form, OTHER_TAB))

    first, second = since[0] if since else edit, SECOND if SECOND in since else new
    assert shown[5:] == [(5, WHY[1], first), (6, WHY[1], second)]


def test_the_old_tab_closed_while_its_form_is_still_read_leaves_the_new_one_unfailed(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = start_code_fill(client)
        _set(engine, aid, lock_tab=TAB, lock_set_at=AT)
        with cast(Any, client.app).state.watch.runner.lock(form_reader.AGENT, application_id=aid):
            _clicked(client)
            path = f"/api/browser/locks/{aid}/failure"
            closed = client.post(path, json={"tab_id": TAB}, headers=EXTENSION).status_code

    row = _row(engine, aid)
    assert (closed, row["fill_error"], row["form_agent_error"]) == (409, None, None)
    assert (row["copilot_tab_id"], row["lock_tab"]) == (OTHER_TAB, None)


def test_a_workday_form_past_its_first_page_is_handed_whole_to_the_form_filler(
    tmp_path: Path, engine: Engine
):
    """The new tab opens on the first page, and code fills a form's last page only."""
    answers = drafted_answers()
    answers[0].output["answers"] = {"4": [{"text": WHY_TEXT, "facts": ["F3"]}]}
    answers[1].output["verdicts"].pop()
    backend = Chrome(*answers, _refill(), during=opens_its_tab(engine))
    with code_fill_client(tmp_path, backend) as client:
        aid = start_workday(client)
        post_workday_page(client, aid, FORM[:4])
        report_fills(client, aid, IDENTITY_HELD)
        post_workday_page(client, aid, [read_field("Pourquoi Northwind ?", "textarea")])
        assert get_application(engine, aid).state == "answers_checked"
        _clicked(client, url=JOB)
        first = post_form(client, aid, FORM[:4], OTHER_TAB, url=APPLY).json()["answer"]
        read_locks(client)

    [sent] = filler_inputs(backend)
    assert (first, sent["tab_id"]) == ("agent", OTHER_TAB)
    assert [action["field"] for action in sent["actions"]] == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("state", ["filled", "reviewed", "form_checked"])
@pytest.mark.parametrize(
    "columns",
    [
        {},
        {"fill_error": "fill_lock_failed", "copilot_tab_id": None, "lock_tab": None},
        {"fill_again_at": AT - timedelta(minutes=5), "fill_error": "fill_agent_timeout"},
        {"copilot_taken_over_at": AT},
        AGENTS,
    ],
)
def test_a_filled_form_is_filled_again_once_in_the_new_tab_with_the_candidates_edits(
    tmp_path: Path, engine: Engine, state: str, columns: dict[str, Any]
):
    old = {
        "copilot_saved": [{"fields": [{"label": "Nom", "value": "Dupont-Martin"}]}],
        "copilot_fields": [{"fields": [{"label": "Prénom", "value": "Jeannette"}]}],
        "fast_apply_at": AT,
    }
    backend = Chrome(*drafted_answers(), during=opens_its_tab(engine))
    with code_fill_client(tmp_path, backend) as client:
        aid = _filled(client, engine, state, **old, **columns)
        cast(Any, backend)._results.append(_refill())
        before = len(state_moves(engine, aid))
        _clicked(client)
        asked = _row(engine, aid)
        read_locks(client)
        read_locks(client)
        page = [{"label": "Prénom", "value": "Jeanne"}, {"label": "CV", "value": ""}]
        sent = client.post(
            f"/api/browser/copilot/{aid}/sent", json={"fields": page}, headers=EXTENSION
        )
        review = client.get(f"/api/applications/{aid}/review").json()

    assert (asked["state"], asked["fill_again_at"], asked["fill_error"]) == ("filled", AT, None)
    assert (asked["fast_apply_stopped"], asked["send_authorized_at"]) == ("taken_over", None)
    moved = [m[1:] for m in state_moves(engine, aid)[before:]]
    assert moved == [BACK] * (state != "filled") + [("sent", "candidate")]
    [run] = filler_inputs(backend)
    assert (run["tab_id"], run["actions"][1]["value"]) == (OTHER_TAB, "Dupont-Martin")
    assert get_application(engine, aid).fill_count == 2
    # compared with the new tab's read alone, not the page the old one had turned
    assert sent.status_code == 204
    assert "Prénom" not in [c["label"] for c in review["send_corrections"]]


def test_a_send_left_unconfirmed_stays_asked_about_with_what_was_read_at_its_click(
    tmp_path: Path, engine: Engine
):
    read = [{"fields": [{"label": "Prénom", "value": "Jeannette"}]}]
    asked: dict[str, Any] = {"copilot_send_unconfirmed_at": AT}
    asked |= {"copilot_send_note": "review_running"}
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = _filled(client, engine, **asked, copilot_fields=read)
        _clicked(client)
        params = {"url": URL}
        status = client.get("/api/browser/copilot", params=params, headers=EXTENSION).json()

    row = _row(engine, aid)
    assert (status["send_unconfirmed"], status["filling_again"]) == (True, True)
    assert {name: row[name] for name in asked} == asked and row["copilot_fields"] == read


@pytest.mark.parametrize("state", ["answers_checked", "filled", "reviewed"])
def test_the_form_filler_at_work_in_another_tab_refuses_the_click_and_nothing_is_written(
    tmp_path: Path, engine: Engine, state: str
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        if state == "answers_checked":
            aid = planned_application(client, engine)
        else:
            aid = _filled(client, engine, state)
        _set(engine, aid, fast_apply_at=AT)
        before, moves = _row(engine, aid), state_moves(engine, aid)
        with cast(Any, client.app).state.watch.runner.lock(FORM_FILLER, application_id=aid):
            refused = [_click(client) for _ in range(2)]
            same = _click(client, TAB).status_code
        assert _answers(refused) == [(409, "refused_filling")] * 2
        kept = _row(engine, aid)
        assert {k for k in kept if kept[k] != before[k]} <= {"updated_at"}  # the same tab's click
        assert (same, state_moves(engine, aid)) == (202, moves)
        _clicked(client)  # once it is done, the click goes on

    assert get_application(engine, aid).copilot_tab_id == OTHER_TAB


@pytest.mark.parametrize("columns", [{}, {"send_authorized_at": AT}, {"send_error": "captcha"}])
def test_a_validated_application_is_refused_before_and_at_the_click_and_nothing_is_written(
    tmp_path: Path, engine: Engine, columns: dict[str, Any]
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = _filled(client, engine, "validated", **AGENTS, **columns)
        before = _row(engine, aid)
        page = {"url": URL, "html": PAGE}
        preview = client.post("/api/browser/copilot/preview", json=page, headers=EXTENSION).json()
        refused = [_click(client) for _ in range(2)]

    assert preview["refusal"] == {"status": 409, "detail": "refused_validated"}
    assert _answers(refused) == [(409, "refused_validated")] * 2
    assert _row(engine, aid) == before


@pytest.mark.parametrize("state", ["answers_checked", "filled"])
def test_the_same_tab_given_again_changes_nothing_of_what_it_holds(
    tmp_path: Path, engine: Engine, state: str
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        if state == "filled":
            aid = _filled(client, engine)
        else:
            aid = planned_application(client, engine)
            report_fills(client, aid, IDENTITY_HELD)
        at = {"copilot_step_at": AT, "copilot_google_at": AT}
        _set(engine, aid, copilot_fields=[{"fields": []}], fast_apply_at=AT, **at)
        before = _row(engine, aid)
        _clicked(client, TAB)
        after = _row(engine, aid)
        read_locks(client)
        runs = agent_names(cast(Any, client.app).state.watch.runner.backend)

    assert {k for k in after if after[k] != before[k]} <= {"updated_at"}
    assert FORM_FILLER not in runs


@pytest.mark.parametrize("state", ["answers_checked", "filled"])
def test_two_clicks_at_once_from_two_tabs_start_one_fill_in_the_tab_that_won(
    tmp_path: Path, engine: Engine, state: str
):
    backend = Chrome(*drafted_answers(), during=opens_its_tab(engine))
    with code_fill_client(tmp_path, backend) as client:
        aid = planned_application(client, engine) if state == GATE[1] else _filled(client, engine)
        if state == GATE[1]:
            _set(engine, aid, read_in_chrome_at=AT, fill_error="timeout")
        cast(Any, backend)._results.append(_refill())
        tabs = (OTHER_TAB, OTHER_TAB + 1)
        answers = overlapping_calls(client, *(lambda t=t: _click(client, t) for t in tabs))
        won = get_application(engine, aid).copilot_tab_id
        read_locks(client)
        read_locks(client)
        [other] = [tab for tab in tabs if tab != won]
        lost = post_form(client, aid, PLANNED, other).status_code

    assert [answer.status_code for answer in answers] == [202, 202]
    assert ([run["tab_id"] for run in filler_inputs(backend)], lost) == ([won], 409)


def test_a_report_of_the_old_tab_at_the_same_moment_never_leaves_the_new_one_empty_and_filled(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = planned_application(client, engine)
        clicked, reported = overlapping_calls(
            client, lambda: _click(client), lambda: report_fills(client, aid, ALL_HELD)
        )

    app = get_application(engine, aid)
    assert (clicked.status_code, app.copilot_tab_id) == (202, OTHER_TAB)
    if reported.status_code == 204:  # it came first: filled, then asked again
        assert (app.state, app.fill_again_at) == ("filled", AT)
    else:
        assert (app.state, app.code_fill_reports) == ("answers_checked", {})


def test_an_application_sent_since_the_click_read_it_is_refused(
    tmp_path: Path, engine: Engine, monkeypatch: pytest.MonkeyPatch
):
    with code_fill_client(tmp_path, Chrome(*drafted_answers())) as client:
        aid = _filled(client, engine)
        known = copilot.known

        def then_sent(*args: Any) -> Any:
            read = known(*args)
            assert [a.state for a in read[1].values()] == ["filled"]
            with Session(engine) as session, session.begin():
                move(session, session.get_one(Application, aid), "sent", Actor.CANDIDATE)
            return read

        monkeypatch.setattr(copilot, "known", then_sent)
        refused = _click(client)

    with Session(engine) as session:
        offer = session.get_one(Offer, get_application(engine, aid).offer_id)
    assert (refused.status_code, refused.json()["detail"]["duplicate"]["offer_id"]) == (
        409,
        offer.id,
    )
    app = get_application(engine, aid)
    assert (app.state, app.copilot_tab_id, app.fill_again_at) == ("sent", TAB, None)
