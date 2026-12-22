"""Read again: the form_reader reads the form of an application drafted or later, below its form
check, once more; the answers follow their fields. The real app, database and hook; the models are
mocked."""

from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
from chrome_filling import FILLED as SHOWN
from chrome_filling import NO_PROBLEM, ask_for_fills, fill_client, filled_result, opens_its_tab
from chrome_reading import (
    CV,
    NAME,
    Chrome,
    add_application,
    agent_opens_its_tab,
    chrome_app,
    chrome_call,
    form_read,
    get_application,
    served_app,
    wait_until,
)
from chrome_reading import engine as engine  # fixture
from demo_cv import demo_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, FailureKind, Usage
from applai.models import AgentRun, Application, CvChange, DraftAnswer, Label, StateChange

pytestmark = pytest.mark.usefixtures("profile_with_cv")

NOW = datetime(2026, 12, 14, 9, 0)
type Field = dict[str, Any]


def _field(label: str, kind: str = "textarea", *options: str) -> Field:
    return {"label": label, "type": kind, "required": True, "options": list(options)}


WHY, PROJECT = _field("Pourquoi Brightlake ?"), _field("Votre projet le plus marquant ?")
TOOLS, HOBBY = _field("Vos outils préférés ?"), _field("Vos loisirs ?")
LETTER = _field("Lettre de motivation", "file")
YEARS = _field("Années d'expérience", "select")  # read before its choices were captured
OLD = [NAME, CV, YEARS, WHY, PROJECT, TOOLS, HOBBY, LETTER]
CHOICES = {**YEARS, "options": ["0 à 2", "3 à 5", "6 et plus"]}
SHOUTED = {**WHY, "label": "POURQUOI BRIGHTLAKE"}  # the same label, folded
DOCUMENT = _field("Document complémentaire", "file")  # the letter's slot under another label
NEW = [NAME, CHOICES, PROJECT, SHOUTED, _field("Votre plus grand défi ?"), TOOLS, CV, DOCUMENT]
READ_AGAIN = ["drafted", "answers_checked", "filled", "reviewed"]
PLAN = [{"field": 3, "label": WHY["label"], "kind": "fill", "value": "Le texte de Pourquoi."}]
FORGOTTEN: dict[str, Any] = {
    "fill_plan": PLAN,
    "fill_fields": OLD,
    "fill_choices": [],
    "unread_fields": [],
    "filled_fields": SHOWN,
    "review_problems": [],
    "send_authorized_at": NOW,
    "fast_apply_at": NOW,
    "fast_apply_stopped": "fill_again",
    "lock_tab": 900,
    "lock_set_at": NOW,
}
CV_KEPT = {"cv_photo": "without", "cv_headline": "Data engineer"}
USAGE = Usage(model="claude-opus-5-5")
SENTENCE = "Je suis data engineer depuis six ans."
WRITTEN = {"answers": {"4": [{"text": SENTENCE, "facts": ["F1"]}]}}
DRAFTED = AgentResult(output=WRITTEN, usage=USAGE)
JUDGED = AgentResult(output={"verdicts": [{"supported": True, "reason": None}]}, usage=USAGE)
DECIDED = {3: "accepted", 4: "edited", 5: "pending", 6: "accepted", 7: "accepted"}
FAILURES = {
    "form_agent_chrome": form_read(error="chrome_not_connected"),
    "form_agent_failed": form_read(error="no_form"),
    "form_agent_sign_in": form_read(error="sign_in"),
    "form_agent_unreadable": form_read(),
    "form_agent_timeout": AgentError("form_reader", FailureKind.TIMEOUT),
}


def _application(engine: Engine, state: str, form: list[Field] = OLD, **more: Any) -> int:
    """The fictional Brightlake application in state, filled and reviewed, each of its answers
    with its decision and a label, its CV change rejected."""
    values: dict[str, Any] = {**FORGOTTEN, **CV_KEPT, "read_in_chrome_at": NOW, **more}
    application_id = add_application(engine, state=state, form_fields=form, **values)
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        ids = {"user_id": 1, "application_id": application_id}
        for at, status in DECIDED.items():
            answer = DraftAnswer(field_index=at, label=OLD[at]["label"], status=status, **ids)
            answer.kind = "cover_letter" if at == 7 else "question"
            answer.text, answer.edited_text = f"Texte {at}", "Mon texte." if at == 4 else None
            answer.sentences, answer.judge_issues = [], []
            session.add(answer)
            session.flush()
            label = Label(offer_id=offer_id, level="answers", decision=status, reasons=[], **ids)
            label.correction, label.answer_id = False, answer.id
            session.add(label)
        change = CvChange(op="drop", path="skills", old_text="SQL", facts=[], **ids)
        change.status = "rejected"
        session.add(change)
        if "page" in form[0]:  # its last page had its own answers gate
            page = StateChange(offer_id=offer_id, actor="form_capture", **ids)
            page.from_state, page.to_state = "answers_checked", "form_captured"
            session.add(page)
    return application_id


def _values(engine: Engine, application_id: int) -> dict[str, Any]:
    """The application's state, form, fill, review and answers: what a failed read keeps."""
    columns = ("state", "form_fields", "read_in_chrome_at", "review_error", *FORGOTTEN, *CV_KEPT)
    application = get_application(engine, application_id)
    kept = {column: getattr(application, column) for column in columns}
    return kept | {"answers": _answers(engine, application_id)}


def _answers(engine: Engine, application_id: int) -> list[tuple[Any, ...]]:
    query = select(DraftAnswer).where(DraftAnswer.application_id == application_id)
    with Session(engine) as session:
        rows = session.scalars(query.order_by(DraftAnswer.field_index))
        return [(a.field_index, a.label, a.edited_text or a.text, a.status) for a in rows]


def _read_again(client: TestClient, application_id: int) -> int:
    return client.post(f"/api/applications/{application_id}/read-again").status_code


def _row(client: TestClient, application_id: int) -> dict[str, Any]:
    board = client.get("/api/applications").json()
    return next(row for rows in board.values() for row in rows if row["id"] == application_id)


@pytest.mark.parametrize("paged", [False, True], ids=["at once", "page by page"])
@pytest.mark.parametrize("state", READ_AGAIN)
def test_a_form_read_again_keeps_the_answers_of_its_fields_and_drafts_only_the_others(
    tmp_path: Path, engine: Engine, state: str, paged: bool
):
    old, new = OLD, NEW
    if paged:
        old, new = ([{**f, "page": 1 + (i > 3)} for i, f in enumerate(form)] for form in (OLD, NEW))
    application_id = _application(engine, state, old)
    backend = Chrome(form_read(*new), DRAFTED, JUDGED)
    path = f"/api/applications/{application_id}"

    with fill_client(tmp_path, backend) as client:
        started = _read_again(client, application_id)
        stored, answers = get_application(engine, application_id), _answers(engine, application_id)
        draft = client.get(f"{path}/draft").json()
        for answer in draft["answers"]:
            if answer["status"] == "pending":
                client.post(f"{path}/draft/{answer['id']}", json={"decision": "accept"})
        checked = client.post(f"{path}/answers-checked").status_code

    assert (started, stored.state, stored.form_fields) == (202, "drafted", new)
    assert answers == [
        (2, PROJECT["label"], "Mon texte.", "edited"),
        (3, SHOUTED["label"], "Texte 3", "accepted"),
        (4, NEW[4]["label"], SENTENCE, "pending"),
        (5, TOOLS["label"], "Texte 5", "pending"),
        (7, DOCUMENT["label"], "Texte 7", "accepted"),
    ]
    assert [a["field_index"] for a in draft["answers"]] == [2, 3, 4, 5, 7]  # the whole form's gate
    assert [spec.name for spec in backend.specs] == ["form_reader", "drafting", "drafting_judge"]
    assert [c["status"] for c in draft["cv_changes"]] == ["rejected"]  # not tailored again
    assert draft["cv_headline"] == "Data engineer"
    assert {name: getattr(stored, name) for name in FORGOTTEN} == dict.fromkeys(FORGOTTEN)
    plan = get_application(engine, application_id).fill_plan or []
    texts = {a["field"]: a["value"] for a in plan if a["kind"] == "fill" and a["field"]}
    assert (checked, texts) == (204, {2: "Mon texte.", 3: "Texte 3", 4: SENTENCE, 5: "Texte 5"})
    with Session(engine) as session:
        moves = session.scalars(select(StateChange).order_by(StateChange.id)).all()[paged:]
        labels = session.scalars(select(Label.answer_id).order_by(Label.id)).all()[:5]
    assert [(m.from_state, m.to_state, m.actor) for m in moves][:2] == [
        (state, "form_captured", "candidate"),
        ("form_captured", "drafted", "drafting"),
    ]
    assert [answer_id is None for answer_id in labels] == [False, False, False, True, False]


def test_two_fields_of_one_label_keep_their_order_and_a_letter_with_no_slot_goes(
    tmp_path: Path, engine: Engine
):
    more: dict[str, Any] = {"answer_variants": {"4": {}, "1": {}}, "rewrite_state": {"done": [4]}}
    twice = [NAME, CV, NAME, WHY, WHY, WHY, WHY, LETTER]
    application_id = _application(engine, "drafted", twice, draft_error="x", **more)

    with fill_client(tmp_path, Chrome(form_read(WHY, NAME, WHY, WHY))) as client:
        assert _read_again(client, application_id) == 202

    application, answers = get_application(engine, application_id), _answers(engine, application_id)
    assert [(at, text) for at, _, text, _ in answers] == [
        (0, "Texte 3"),
        (2, "Mon texte."),
        (3, "Texte 5"),
    ]
    assert (application.state, application.draft_error) == ("drafted", None)
    assert (application.answer_variants, application.rewrite_state) == ({"1": {}}, None)


@pytest.mark.parametrize("state", READ_AGAIN)
def test_a_failed_read_changes_nothing_says_why_and_the_next_read_clears_it(
    tmp_path: Path, engine: Engine, state: str
):
    application_id = _application(engine, state, fill_error="fill_lock_failed")
    before = _values(engine, application_id)
    backend = Chrome(*FAILURES.values(), form_read(*NEW), DRAFTED, JUDGED)

    with fill_client(tmp_path, backend) as client:
        cause = _row(client, application_id)["cause"]
        for code in FAILURES:
            assert _read_again(client, application_id) == 202
            row = _row(client, application_id)
            assert (row["form_agent_error"], row["cause"]) == (code, cause)
            assert _values(engine, application_id) == before
        assert get_application(engine, application_id).fill_error == "fill_lock_failed"
        assert _read_again(client, application_id) == 202
        assert _row(client, application_id)["form_agent_error"] is None

    assert get_application(engine, application_id).state == "drafted"
    assert [hook["state"]["tab"] for hook in backend.hooks] == [None] * 6  # a new tab each


@pytest.mark.parametrize("step", ["reopen-answers", "fill-again", "review"])
def test_the_next_step_that_succeeds_clears_the_failure(tmp_path: Path, engine: Engine, step: str):
    review = {"review_problems": None, "review_error": "timeout"} if step == "review" else {}
    application_id = _application(engine, "reviewed", [NAME, CV], **review)
    tab, filled = opens_its_tab(engine), [filled_result()] if step == "fill-again" else []

    def during(settings: Path) -> None:
        if backend.hooks[1:]:  # the form_filler's run
            tab(settings)

    backend = Chrome(form_read(error="no_form"), *filled, NO_PROBLEM, during=during)
    with fill_client(tmp_path, backend) as client:
        _read_again(client, application_id)
        failed = get_application(engine, application_id).form_agent_error
        assert client.post(f"/api/applications/{application_id}/{step}").is_success
        ask_for_fills(client)

    application = get_application(engine, application_id)
    after = (application.form_agent_error, application.form_agent_reason)
    assert (failed, after) == ("form_agent_failed", (None, None))


def test_a_read_is_refused_in_any_other_state_on_copilot_by_hand_or_while_an_agent_works(
    tmp_path: Path, engine: Engine
):
    stays = ["created", "form_captured", "form_checked", "validated", "sent", "refused", "dropped"]
    refused = [_application(engine, state) for state in stays]
    refused.append(_application(engine, "drafted", copilot_at=NOW))
    refused.append(_application(engine, "drafted", by_hand_at=NOW))
    busy = _application(engine, "filled", review_error="x", form_agent_error="form_agent_failed")
    review: list[int] = []

    class Reviewing(Chrome):
        def run(self, spec: Any) -> AgentResult:  # Review takes no lock: it runs
            review.append(_read_again(client, busy))
            return super().run(spec)

    backend = Reviewing(NO_PROBLEM)
    app = chrome_app(tmp_path, backend)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        runner, codes = app.state.watch.runner, [_read_again(client, i) for i in refused]
        for agent in ("form_reader", "drafting", "cv_tailoring", "form_filler"):
            with runner.lock(agent, application_id=busy):
                codes.append(_read_again(client, busy))
        assert get_application(engine, busy).form_agent_error == "form_agent_failed"
        app.state.address = None
        assert [_read_again(client, i) for i in (999, busy)] == [404, 503]
        app.state.address = "http://127.0.0.1:9"
        client.post(f"/api/applications/{busy}/review")
        assert runner.held("form_reader") == 0

    assert (codes, review, backend.hooks) == ([409] * 13, [409], [])


def test_while_the_form_is_read_a_second_ask_is_refused_and_no_fill_starts(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine, "answers_checked")
    second: list[int] = []

    def during(_: Path) -> None:
        if not second:
            second.append(_read_again(client, application_id))
            ask_for_fills(client)

    backend = Chrome(form_read(error="no_form"), filled_result("no_form"), during=during)
    with fill_client(tmp_path, backend) as client:
        first = _read_again(client, application_id)
        read = [spec.name for spec in backend.specs]
        ask_for_fills(client)  # the plan is whole: filled once the read ended

    assert (first, second, read) == (202, [409], ["form_reader"])
    assert [spec.name for spec in backend.specs] == ["form_reader", "form_filler"]


@pytest.mark.parametrize("closes", [True, False], ids=["gate closed", "a rewrite runs"])
def test_a_read_that_ends_on_an_application_moved_or_worked_on_stores_nothing_and_says_so(
    tmp_path: Path, engine: Engine, closes: bool
):
    application_id = _application(engine, "drafted")
    with Session(engine) as session, session.begin():
        for answer in session.scalars(select(DraftAnswer)):
            answer.status = "accepted"
    answers = _answers(engine, application_id)

    def during(_: Path) -> None:
        if closes:
            client.post(f"/api/applications/{application_id}/answers-checked")
        else:
            app.state.watch.runner.lock("drafting", application_id=application_id)

    app = chrome_app(tmp_path, Chrome(form_read(*NEW), during=during))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        assert _read_again(client, application_id) == 202
        row = _row(client, application_id)

    application = get_application(engine, application_id)
    state = "answers_checked" if closes else "drafted"
    assert (row["state"], row["form_agent_error"]) == (state, "form_agent_failed")
    assert "pendant la lecture" in row["form_agent_reason"]
    assert (application.form_fields, _answers(engine, application_id)) == (OLD, answers)
    planned = {a["field"]: a["value"] for a in application.fill_plan or [] if a["kind"] == "fill"}
    assert planned[3] == ("Texte 3" if closes else PLAN[0]["value"])


def test_the_reader_s_tab_is_locked_apart_and_a_validation_meanwhile_sends_the_last_fill_s(
    tmp_path: Path, engine: Engine
):
    short: dict[str, Any] = {"form": [NAME, CV], "fill_fields": [NAME, CV], "fill_plan": []}
    short["send_authorized_at"] = None  # the validation meanwhile gives it
    failed, validated = (_application(engine, "reviewed", **short) for _ in range(2))
    seen: list[Any] = []

    def during(settings: Path) -> None:
        application_id = validated if seen else failed
        locks = f"{url}/api/browser/locks"
        agent_opens_its_tab(settings, url, application_id)
        listed = [k for k in httpx2.get(locks).json() if k["application_id"] == application_id]
        seen.append([(k["tab_id"], k["set"]) for k in listed])
        seen.append(chrome_call(settings, "PreToolUse", "find", tabId=102))
        if application_id == failed:  # the reader's tab closes: its agent is stopped
            httpx2.post(f"{locks}/{failed}/failure", json={"tab_id": 102})
            seen.append(httpx2.get(f"{locks}/{failed}").json()["status"])
        else:
            validate = f"{url}/api/applications/{validated}/validate-and-authorize"
            seen.append(httpx2.post(validate, json={"state": "reviewed"}).status_code)

    app = chrome_app(tmp_path, Chrome(form_read(error="no_form"), form_read(*NEW), during=during))
    with served_app(app) as url:
        for application_id in (failed, validated):
            httpx2.post(f"{url}/api/applications/{application_id}/read-again")
            wait_until(lambda: app.state.watch.runner.held("form_reader") == 0)
        locks = httpx2.get(f"{url}/api/browser/locks").json()
        sends = httpx2.get(f"{url}/api/browser/sends").json()

    both = [(900, True), (102, True)]  # a call in the reader's tab passes: 0
    assert seen == [both, 0, "failed", both, 0, 204]
    assert [(k["application_id"], k["tab_id"], k["set"]) for k in locks] == [(failed, 900, True)]
    kept = get_application(engine, failed)
    assert (kept.lock_tab, kept.lock_set_at, kept.fill_error) == (900, NOW, None)
    assert [(s["application_id"], s["tab_id"]) for s in sends] == [(validated, 900)]
    moved = get_application(engine, validated)
    assert (moved.state, moved.form_fields, moved.form_agent_error) == (
        "validated",
        [NAME, CV],
        None,
    )


def test_a_drafting_that_fails_after_the_read_keeps_the_answers_and_a_retry_drafts_the_others(
    tmp_path: Path, engine: Engine
):
    demo_cv_sources(tmp_path, "fr")  # CV tailoring would run
    application_id = _application(engine, "drafted")
    path, down = f"/api/applications/{application_id}", AgentError("drafting", FailureKind.TIMEOUT)

    def during(_: Path) -> None:  # the candidate edits « Vos outils préférés ? » meanwhile
        client.post(f"{path}/draft/3", json={"decision": "edit", "text": "Airflow."})

    backend = Chrome(form_read(*NEW), down, DRAFTED, JUDGED, during=during)
    with fill_client(tmp_path, backend) as client:
        _read_again(client, application_id)
        failed, kept = get_application(engine, application_id), _answers(engine, application_id)
        retried = client.post(f"{path}/draft").status_code

    assert (failed.state, failed.draft_error) == ("form_captured", str(down))
    texts = {at: text for at, _, text, _ in kept}
    assert texts == {2: "Mon texte.", 3: "Texte 3", 5: "Airflow.", 7: "Texte 7"}
    assert (retried, get_application(engine, application_id).state) == (202, "drafted")
    assert [a for a in _answers(engine, application_id) if a[0] != 4] == kept
    assert [spec.name for spec in backend.specs][1:] == ["drafting", "drafting", "drafting_judge"]


@pytest.mark.parametrize("state", READ_AGAIN)
def test_a_read_cut_short_by_a_stop_leaves_the_fill_and_the_review_whole(
    tmp_path: Path, engine: Engine, state: str
):
    application_id = _application(engine, state)
    before, offer_id = _values(engine, application_id), get_application(engine, 1).offer_id
    run = AgentRun(user_id=1, offer_id=offer_id, application_id=application_id, duration_ms=0)
    run.agent, run.model, run.outcome = "form_reader", "claude-sonnet-5-5", "running"
    run.started_at = NOW
    with Session(engine) as session, session.begin():
        session.add(run)

    with fill_client(tmp_path, Chrome()) as client:
        assert _row(client, application_id)["form_agent_error"] == "form_agent_failed"

    assert _values(engine, application_id) == before
    assert get_application(engine, application_id).fill_error is None
