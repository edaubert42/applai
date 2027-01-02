"""The candidate asks from applAI for the tab of an unfinished application, at any step, and copilot
goes on in the tab the extension posts (#1537, ADR 0028). The real app, SQLite and migrations; the
models are mocked.

Paths of resume_asked_at: asked again, its 10 minutes over, the tab posted (another, copilot's own,
the agent's), two posts at once, a post as it is asked again, a refused post, the extension's click,
Take over, the form read meanwhile, the offer closed, validated, sent, dropped then rescued. By
hand: test_by_hand_resumed.py."""

from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from chrome_filling import NO_PROBLEM, filled_result, opens_its_tab
from chrome_reading import (
    CV,
    EXTENSION,
    FORM,
    NAME,
    WHY,
    Chrome,
    add_application,
    form_read,
    get_application,
    read_now,
)
from code_filling import (
    NOON,
    OTHER_TAB,
    TAB,
    URL,
    agent_names,
    code_fill_client,
    filler_inputs,
    overlapping_calls,
    read_locks,
    state_moves,
)
from code_filling import engine as engine  # fixture
from copilot_pages import copilot as click
from copilot_tab_asks import accept_offer, post_tab
from demo_cv import demo_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, inspect
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind
from applai.app import create_app
from applai.form.fill_queue import FORM_FILLER
from applai.models import Application, Offer
from applai.texts import form_reader

AT = NOON.replace(tzinfo=None)
BEFORE = AT - timedelta(minutes=5)
HERE = {"Origin": "http://127.0.0.1"}  # applAI's own page
ENGLISH = "We are looking for a data engineer to join our team and build the platform with us."
UNFINISHED = ["created", "form_captured", "drafted", "answers_checked"]
FILLED = ["filled", "reviewed", "form_checked"]
PLAN = [{"field": 0, "label": NAME["label"], "kind": "fill", "value": "Jeanne Dupont"}]
SHOWN = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None}]
PROBLEM = {"severity": "warning", "field": "CV", "message": "À relire."}
OWN = {"copilot_at": AT, "copilot_tab_id": TAB, "copilot_language": "fr", "copilot_photo": "auto"}


def _application(engine: Engine, state: str, **columns: Any) -> int:
    """Brightlake's application the agents took to state, its last tab TAB."""
    values: dict[str, Any] = {"state": state, "lock_tab": TAB, "lock_set_at": AT}
    if state != "created":
        values |= {"form_fields": [NAME, CV], "read_in_chrome_at": AT}
    if state not in ("created", "form_captured", "drafted"):
        values |= {"fill_plan": PLAN}
    if state in FILLED:
        values |= {"filled_fields": SHOWN, "fill_count": 1, "review_problems": [PROBLEM]}
    return add_application(engine, **(values | columns))


def _set(engine: Engine, aid: int, **columns: Any) -> None:
    """Write these columns, closed_at on the application's offer."""
    with Session(engine) as session, session.begin():
        app = session.get_one(Application, aid)
        for name, value in columns.items():
            offers = name in ("closed_at", "description")
            setattr(session.get_one(Offer, app.offer_id) if offers else app, name, value)


def _row(engine: Engine, aid: int) -> dict[str, Any]:
    app = get_application(engine, aid)
    return {c.key: getattr(app, c.key) for c in inspect(Application).column_attrs}


def _changed(engine: Engine, aid: int, before: dict[str, Any]) -> set[str]:
    after = _row(engine, aid)
    return {name for name in after if after[name] != before[name]} - {"updated_at"}


def _ask(client: TestClient, aid: int) -> tuple[int, Any]:
    answer = client.post(f"/api/applications/{aid}/resume", headers=HERE)
    return answer.status_code, answer.json() and answer.json()["detail"]


def _asked(client: TestClient, aid: int) -> None:
    assert _ask(client, aid) == (202, None)


def _listed(client: TestClient) -> list[tuple[int, str, bool]]:
    rows = client.get("/api/browser/code-fills", headers=EXTENSION).json()
    return [(row["application_id"], row["url"], row["front"]) for row in rows]


def _runner(client: TestClient) -> AgentRunner:
    return cast(Any, client.app).state.watch.runner


@pytest.mark.parametrize("state", UNFINISHED + FILLED)
def test_an_ask_is_kept_the_state_stays_and_no_agent_starts(
    tmp_path: Path, engine: Engine, state: str
):
    backend = Chrome()
    with code_fill_client(tmp_path, backend) as client:
        aid = _application(engine, state)
        before = _row(engine, aid)
        _asked(client, aid)
        first = _row(engine, aid)["resume_asked_at"]
        cast(Any, client.app).state.clock = lambda: NOON + timedelta(minutes=2)
        _asked(client, aid)

    assert _changed(engine, aid, before) == {"resume_asked_at"}
    assert (first, _row(engine, aid)["resume_asked_at"]) == (AT, AT + timedelta(minutes=2))
    assert (state_moves(engine, aid), agent_names(backend)) == ([], [])


REFUSED: list[tuple[str, dict[str, Any], str]] = [
    ("sent", {}, "refused_sent"),
    ("refused", {}, "refused_by_company"),
    ("dropped", {}, "refused_dropped"),
    ("validated", {}, "refused_validated"),
    ("validated", {"send_authorized_at": AT}, "refused_validated"),
    ("sent", {"by_hand_at": AT}, "refused_sent"),
    ("dropped", {"by_hand_at": AT}, "refused_dropped"),
    ("created", {"by_hand_at": AT, "closed_at": AT}, "refused_offer_closed"),
    ("reviewed", {"closed_at": AT}, "refused_offer_closed"),
]


@pytest.mark.parametrize(("state", "columns", "code"), REFUSED)
def test_a_refused_ask_names_its_cause_and_writes_nothing(
    tmp_path: Path, engine: Engine, state: str, columns: dict[str, Any], code: str
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, state)
        _set(engine, aid, **columns)
        before = _row(engine, aid)
        assert [_ask(client, aid) for _ in range(2)] == [(409, code)] * 2
        assert (_changed(engine, aid, before), _listed(client)) == (set(), [])


def test_an_unknown_ask_one_in_the_demo_and_one_without_the_watch_are_refused(
    tmp_path: Path, engine: Engine
):
    aid, foreign = _application(engine, "drafted"), _application(engine, "drafted", user_id=2)
    with code_fill_client(tmp_path, Chrome()) as client:
        assert [_ask(client, i)[0] for i in (999, foreign)] == [404, 404]
    for demo, answer in ((True, (403, "refused_demo")), (False, (503, "refused_watch_off"))):
        app = create_app(tmp_path, frontend_dir=tmp_path / "none", demo=demo)
        with TestClient(app, base_url="http://127.0.0.1") as other:
            assert _ask(other, aid) == answer
    assert _row(engine, aid)["resume_asked_at"] is None


@pytest.mark.parametrize(
    ("source", "text", "kept", "answer"),
    [
        ("fr", ENGLISH, None, (409, "refused_no_cv:en")),
        ("en", None, None, (409, "refused_no_cv:fr")),
        ("en", ENGLISH, {"copilot_language": "fr"}, (409, "refused_no_cv:fr")),
        ("fr", ENGLISH, {"copilot_language": "fr"}, (202, None)),  # its texts are in French
    ],
)
def test_an_ask_needs_a_cv_in_the_applications_language(
    tmp_path: Path, engine: Engine, source: str, text: str | None, kept: Any, answer: Any
):
    demo_cv_sources(tmp_path, source)
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, "drafted", **(kept or {}))
        _set(engine, aid, description=text)
        assert _ask(client, aid) == answer
    assert (_row(engine, aid)["resume_asked_at"] is not None) == (answer[0] == 202)


@pytest.mark.parametrize(
    ("chosen", "language", "photo"),
    [({}, "en", "auto"), ({"copilot_language": "fr", "copilot_photo": "without"}, "fr", "without")],
)
@pytest.mark.parametrize("tab", [TAB, OTHER_TAB])  # taken over, or filled again
def test_the_language_and_the_photo_are_those_chosen_else_the_offers_and_auto(
    tmp_path: Path, engine: Engine, chosen: dict[str, Any], language: str, photo: str, tab: int
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, "filled", **chosen)
        _set(engine, aid, description=ENGLISH)
        _asked(client, aid)
        assert post_tab(client, aid, tab).status_code == 202
    row = _row(engine, aid)
    assert (row["copilot_language"], row["copilot_photo"]) == (language, photo)


def test_an_ask_is_listed_in_front_for_ten_minutes_and_a_just_accepted_offer_as_before(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        read = _application(engine, "filled", form_url_error="page_http:404")
        nothing = _application(engine, "created", form_url=None, form_url_error="page_http:404")
        looked_for = _application(engine, "created", form_url=None)
        accepted, both = accept_offer(client, engine), accept_offer(client, engine, url=f"{URL}-2")
        for aid in (read, nothing, looked_for, both):
            _asked(client, aid)
        now = _listed(client)
        cast(Any, client.app).state.clock = lambda: NOON + timedelta(minutes=10, seconds=1)
        late = _listed(client)
        _asked(client, read)
        again = _listed(client)

    with Session(engine) as session:
        ids = [(aid, _row(engine, aid)["offer_id"]) for aid in (nothing, looked_for)]
        offers = [(aid, session.get_one(Offer, offer).url, True) for aid, offer in ids]
    behind = [(accepted, URL, False), (both, f"{URL}-2", False)]
    assert now == [(read, FORM, True), *offers, behind[0], (both, f"{URL}-2", True)]
    assert (late, again) == (behind, [(read, FORM, True), *behind])


@pytest.mark.parametrize(
    ("state", "columns", "tab"),
    [
        ("filled", {}, TAB),  # the form_filler's
        ("answers_checked", {"fill_error": "timeout"}, TAB),
        ("created", {"form_agent_error": "form_agent_sign_in"}, None),  # the form_reader's
        ("filled", {"read_tab": OTHER_TAB}, TAB),  # read again since: not that reader's
        ("drafted", {"lock_tab": None, "lock_set_at": None, "read_tab": TAB}, None),
        ("created", OWN, TAB),  # copilot's, the form_reader working in it or not
        ("filled", {**OWN, "copilot_tab_id": OTHER_TAB}, OTHER_TAB),
        ("filled", {**OWN, "copilot_tab_id": None, "lock_tab": None}, None),  # closed
    ],
)
def test_an_ask_is_listed_with_its_tab_and_never_the_form_readers(
    tmp_path: Path, engine: Engine, state: str, columns: dict[str, Any], tab: int | None
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, state, **columns)
        _asked(client, aid)
        [listed] = client.get("/api/browser/code-fills", headers=EXTENSION).json()
    assert listed == {"application_id": aid, "url": FORM, "front": True, "tab_id": tab}


@pytest.mark.parametrize("result", [form_read(error="no_form"), form_read(NAME, CV)])
def test_while_the_form_reader_reads_in_its_own_tab_the_ask_waits_for_its_end(
    tmp_path: Path, engine: Engine, result: AgentResult
):
    seen: list[Any] = []

    def during(_: Path) -> None:
        seen.extend([_ask(client, aid), _listed(client), post_tab(client, aid).status_code])

    with code_fill_client(tmp_path, Chrome(result, during=during)) as client:
        aid = add_application(engine, form_url=None, form_url_error="page_http:404")
        read_now(client, aid)
        after = _listed(client)
        posted = post_tab(client, aid, OTHER_TAB).status_code

    assert seen == [(202, None), [], 409]
    assert (after, posted) == ([(aid, FORM, True)], 202)
    state = "answers_checked" if result.output["error"] is None else "created"
    assert (_row(engine, aid)["state"], _row(engine, aid)["copilot_tab_id"]) == (state, OTHER_TAB)


def test_while_it_reads_in_the_candidates_tab_the_ask_brings_that_tab_back(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, "created", **OWN)
        before = _row(engine, aid)
        with _runner(client).lock(form_reader.AGENT, application_id=aid):
            _asked(client, aid)
            assert _listed(client) == [(aid, FORM, True)]
            assert post_tab(client, aid).status_code == 202
        assert (_changed(engine, aid, before), _listed(client)) == (set(), [])


CHECKED = ("drafted", "answers_checked", "copilot")
DRAFTED = [("form_captured", "drafted", "drafting"), CHECKED]
BACK = "filled", "candidate"


@pytest.mark.parametrize("taken", [{}, OWN, OWN | {"copilot_taken_over_at": AT}])
@pytest.mark.parametrize(
    ("state", "columns", "ends", "moves"),
    [
        ("created", {"form_agent_error": "form_agent_timeout"}, "created", []),
        ("form_captured", {"draft_error": "timeout"}, "answers_checked", DRAFTED),
        ("drafted", {}, "answers_checked", [CHECKED]),
        ("answers_checked", {"fill_error": "timeout", "fill_plan": None}, "answers_checked", []),
        ("filled", {}, "filled", []),
        ("reviewed", {}, "filled", [("reviewed", *BACK)]),
        ("form_checked", {}, "filled", [("form_checked", *BACK)]),
    ],
)
def test_in_another_tab_copilot_goes_on_from_the_step_and_the_ask_ends(
    tmp_path: Path, engine: Engine, taken: Any, state: str, columns: Any, ends: str, moves: Any
):
    backend = Chrome(filled_result(), NO_PROBLEM, during=opens_its_tab(engine))
    with code_fill_client(tmp_path, backend) as client:
        aid = _application(engine, state, fast_apply_at=AT, **(columns | taken))
        _asked(client, aid)
        assert post_tab(client, aid, OTHER_TAB).status_code == 202
        row, listed = _row(engine, aid), _listed(client)
        read_locks(client)

    assert (row["state"], state_moves(engine, aid)[: len(moves)]) == (ends, moves)
    assert (row["copilot_at"], row["copilot_tab_id"]) == (AT, OTHER_TAB)
    assert (row["resume_asked_at"], listed) == (None, [])
    errors = ("form_agent_error", "draft_error", "fill_error", "send_authorized_at")
    assert [row[name] for name in errors] == [None] * 4
    assert row["fast_apply_stopped"] == "taken_over"
    runs = [run["tab_id"] for run in filler_inputs(backend)]
    assert runs == [OTHER_TAB] * (ends != "created")  # that one waits for the extension's read


@pytest.mark.parametrize("state", UNFINISHED[:2] + UNFINISHED[3:] + FILLED[:1])
@pytest.mark.parametrize("agent", [None, FORM_FILLER])
def test_in_its_own_tab_the_ask_ends_and_nothing_else_changes(
    tmp_path: Path, engine: Engine, state: str, agent: str | None
):
    backend = Chrome()
    with code_fill_client(tmp_path, backend) as client:
        aid = _application(engine, state, **OWN)
        before = _row(engine, aid)
        _asked(client, aid)
        if agent is None:
            assert post_tab(client, aid).status_code == 202
        else:
            with _runner(client).lock(agent, application_id=aid):
                assert post_tab(client, aid).status_code == 202
        assert (_changed(engine, aid, before), _listed(client)) == (set(), [])
    assert agent_names(backend) == []


@pytest.mark.parametrize("state", UNFINISHED + FILLED[:1])
def test_a_tab_the_candidate_took_over_stays_theirs(tmp_path: Path, engine: Engine, state: str):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, state, copilot_taken_over_at=AT, **OWN)
        before = _row(engine, aid)
        _asked(client, aid)
        assert post_tab(client, aid).status_code == 202
    assert (_changed(engine, aid, before), state_moves(engine, aid)) == (set(), [])


@pytest.mark.parametrize(
    ("state", "columns", "ends"),
    [
        ("created", {"form_agent_error": "form_agent_timeout"}, {"form_agent_error": None}),
        ("form_captured", {"draft_error": "timeout"}, {"state": "answers_checked"}),
        ("answers_checked", {"fill_error": "timeout", "fill_plan": None}, {"fill_error": None}),
        ("filled", {"fill_error": "timeout"}, {"fill_error": None, "fill_again_at": AT}),
    ],
)
def test_in_its_own_tab_a_step_that_failed_starts_again(
    tmp_path: Path, engine: Engine, state: str, columns: dict[str, Any], ends: dict[str, Any]
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, state, **OWN, **columns)
        _asked(client, aid)
        assert post_tab(client, aid).status_code == 202
    row = _row(engine, aid)
    assert {name: row[name] for name in ends} == ends
    assert (row["copilot_tab_id"], row["resume_asked_at"]) == (TAB, None)
    assert state in ("created", "form_captured") or row["fill_plan"] is not None


@pytest.mark.parametrize("state", FILLED)
def test_the_tab_an_agent_filled_is_taken_over_with_its_fill_and_its_review(
    tmp_path: Path, engine: Engine, state: str
):
    backend = Chrome()
    with code_fill_client(tmp_path, backend) as client:
        aid = _application(engine, state, fast_apply_at=AT)
        _asked(client, aid)
        assert post_tab(client, aid).status_code == 202
        [lock] = client.get("/api/browser/locks", headers=EXTENSION).json()
        listed = _listed(client)

    row = _row(engine, aid)
    taken = (row["state"], row["copilot_tab_id"], row["copilot_taken_over_at"])
    assert taken == ("filled", TAB, AT)
    assert (row["filled_fields"], row["review_problems"]) == (SHOWN, [PROBLEM])
    assert (row["fill_again_at"], row["send_authorized_at"]) == (None, None)
    assert (row["fast_apply_stopped"], lock["send"]) == ("taken_over", "candidate")
    assert (listed, row["resume_asked_at"], agent_names(backend)) == ([], None, [])


class _Reviewing(Chrome):
    """Review's model: then runs before its answer."""

    def __init__(self, then: Callable[[], None]) -> None:
        super().__init__(NO_PROBLEM)
        self.then = then

    def run(self, spec: AgentSpec) -> AgentResult:
        self.then()
        return super().run(spec)


def test_in_the_agents_tab_an_agent_at_work_goes_on_and_only_the_ask_ends(
    tmp_path: Path, engine: Engine
):
    seen: list[Any] = []

    def during_review() -> None:
        before = _row(engine, reviewing)
        _asked(client, reviewing)
        seen.append(post_tab(client, reviewing).status_code)
        seen.append(_changed(engine, reviewing, before))

    with code_fill_client(tmp_path, _Reviewing(during_review)) as client:
        filling = _application(engine, "answers_checked")
        before = _row(engine, filling)
        with _runner(client).lock(FORM_FILLER, application_id=filling):
            _asked(client, filling)
            assert post_tab(client, filling).status_code == 202
        assert _changed(engine, filling, before) == set()
        reviewing = _application(engine, "filled", review_problems=None)
        started = client.post(f"/api/applications/{reviewing}/review", headers=HERE)

    assert (started.status_code, seen) == (202, [202, set()])
    row = _row(engine, reviewing)
    assert (row["state"], row["copilot_at"], row["review_error"]) == ("reviewed", None, None)
    assert [problem["field"] for problem in row["review_problems"]] == ["CV"]  # its own, kept


@pytest.mark.parametrize(
    ("state", "columns", "ends"),
    [
        ("created", {"form_agent_error": "form_agent_sign_in"}, {"form_agent_error": None}),
        ("answers_checked", {"fill_error": "timeout", "fill_plan": None}, {"fill_error": None}),
        ("filled", {"fill_again_at": BEFORE, "fill_error": "timeout"}, {"fill_again_at": AT}),
    ],
)
def test_the_agents_tab_that_holds_no_filled_form_goes_on_as_copilots(
    tmp_path: Path, engine: Engine, state: str, columns: dict[str, Any], ends: dict[str, Any]
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, state, **columns)
        _asked(client, aid)
        assert post_tab(client, aid).status_code == 202
    row = _row(engine, aid)
    assert (row["state"], row["copilot_tab_id"], row["copilot_taken_over_at"]) == (state, TAB, None)
    assert row["fill_error"] is None
    assert {name: row[name] for name in ends} == ends


@pytest.mark.parametrize("state", ["drafted", "filled"])
@pytest.mark.parametrize("tabs", [(OTHER_TAB, OTHER_TAB + 1), (TAB, OTHER_TAB)])
def test_of_two_posts_at_once_one_wins_and_one_fill_starts_at_most(
    tmp_path: Path, engine: Engine, state: str, tabs: tuple[int, int]
):
    backend = Chrome(filled_result(), NO_PROBLEM, during=opens_its_tab(engine))
    with code_fill_client(tmp_path, backend) as client:
        aid = _application(engine, state)
        _asked(client, aid)
        answers = overlapping_calls(client, *(lambda t=t: post_tab(client, aid, t) for t in tabs))
        row = _row(engine, aid)
        read_locks(client)
        read_locks(client)

    [won] = [tab for tab, answer in zip(tabs, answers, strict=True) if answer.status_code == 202]
    assert sorted(answer.status_code for answer in answers) == [202, 409]
    assert (row["copilot_tab_id"], row["resume_asked_at"]) == (won, None)
    fills = [] if row["copilot_taken_over_at"] else [won]
    assert [run["tab_id"] for run in filler_inputs(backend)] == fills


def test_a_new_ask_at_the_moment_of_the_post_loses_neither(tmp_path: Path, engine: Engine):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, "filled")
        _asked(client, aid)
        asked, posted = overlapping_calls(
            client, lambda: _ask(client, aid), lambda: post_tab(client, aid, OTHER_TAB)
        )
        left = _listed(client)
    row = _row(engine, aid)
    assert (asked, posted.status_code) == ((202, None), 202)
    assert (row["copilot_tab_id"], row["fill_again_at"]) == (OTHER_TAB, AT)
    assert left == ([(aid, FORM, True)] if row["resume_asked_at"] else [])


def _authorize(client: TestClient, aid: int) -> Any:
    url = f"/api/applications/{aid}/validate-and-authorize"
    return client.post(url, json={"state": "form_checked"}, headers=HERE)


def _send(client: TestClient, aid: int) -> Any:
    return client.post(f"/api/applications/{aid}/sent-outside", headers=HERE)


def _drop(client: TestClient, aid: int) -> Any:
    body = {"reasons": ["offer_closed"]}
    return client.post(f"/api/applications/{aid}/drop", json=body, headers=HERE)


@pytest.mark.parametrize("own", [{}, OWN])
@pytest.mark.parametrize("tab", [TAB, OTHER_TAB])
@pytest.mark.parametrize(
    ("ended", "state", "why"),
    [
        (_authorize, "validated", "refused_validated"),
        (_send, "sent", "refused_sent"),
        (_drop, "dropped", "refused_dropped"),
        ({"closed_at": AT}, "form_checked", "refused_offer_closed"),
    ],
)
def test_an_application_ended_since_the_ask_refuses_the_tab_and_does_not_move(
    tmp_path: Path, engine: Engine, ended: Any, state: str, why: str, tab: int, own: dict[str, Any]
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, "form_checked", **own)
        _asked(client, aid)
        if callable(ended):
            assert cast(Any, ended(client, aid)).is_success
        else:
            _set(engine, aid, **ended)
        before = _row(engine, aid)
        posted = post_tab(client, aid, tab)
        assert (posted.status_code, posted.json()["detail"]) == (409, why)
        assert (_changed(engine, aid, before), _listed(client)) == (set(), [])
    assert before["state"] == state


def test_the_form_filler_at_work_in_another_tab_refuses_the_post_and_the_ask_stays(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        aid = _application(engine, "answers_checked")
        _asked(client, aid)
        before = _row(engine, aid)
        with _runner(client).lock(FORM_FILLER, application_id=aid):
            refused = post_tab(client, aid, OTHER_TAB)
        assert (refused.status_code, refused.json()["detail"]) == (409, "refused_filling")
        assert (_changed(engine, aid, before), _listed(client)) == (set(), [(aid, FORM, True)])
        assert post_tab(client, aid, OTHER_TAB).status_code == 202


def test_a_draft_that_fails_again_shows_on_the_application_and_a_new_ask_starts_it_again(
    tmp_path: Path, engine: Engine
):
    timeout = AgentError("drafting", FailureKind.TIMEOUT)
    backend = Chrome(timeout, timeout)
    with code_fill_client(tmp_path, backend) as client:
        aid = _application(engine, "form_captured", draft_error="timeout", **OWN)
        _set(engine, aid, form_fields=[NAME, WHY])
        for _ in range(2):
            _asked(client, aid)
            assert post_tab(client, aid).status_code == 202
            row = _row(engine, aid)
            assert (row["state"], row["fill_plan"]) == ("form_captured", None)
            assert "timeout" in row["draft_error"]
    assert agent_names(backend).count("drafting") == 2


def test_an_ask_ends_with_the_extensions_click_a_takeover_and_a_drop_later_rescued(
    tmp_path: Path, engine: Engine
):
    with code_fill_client(tmp_path, Chrome()) as client:
        clicked, taken, dropped = (  # three forms: a rescue refuses another application's
            _application(engine, "reviewed", form_url=f"{FORM}/{n}") for n in range(3)
        )
        for aid in (clicked, taken, dropped):
            _asked(client, aid)
        with Session(engine) as session:
            url = session.get_one(Offer, _row(engine, clicked)["offer_id"]).url
        assert click(client, url, tab_id=OTHER_TAB).status_code == 202
        take_over = f"/api/browser/copilot/{taken}/take-over"
        assert client.post(take_over, json={"tab_id": TAB}, headers=EXTENSION).is_success
        assert _drop(client, dropped).is_success
        rescued = client.post(f"/api/applications/{dropped}/rescue", headers=HERE)
        assert (rescued.status_code, _listed(client)) == (204, [])
    assert _row(engine, clicked)["copilot_tab_id"] == OTHER_TAB
