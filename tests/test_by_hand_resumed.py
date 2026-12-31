"""An application by hand is resumed (#1538): once its tab is given it is copilot's for good, its
form is read as any other's, and the letter and the answers already written for it go there word
for word. The real app, SQLite, migrations and PDFs; the network and the models are mocked.

Paths of by_hand_at and of the kept texts: the ask alone, the tab posted (a new one, the one copilot
had), a second post, a text written or drafted again meanwhile, the form read by code or by the
form_reader, on a later page, never found, another application's then rescued and read again, a
Drafting that fails, the answers reopened, the send, the tab closed, added again by its URL."""

import io
import json
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import pytest
from chrome_reading import (
    CV,
    EXTENSION,
    NAME,
    Chrome,
    chrome_app,
    form_read,
    get_application,
)
from code_filling import (
    FORM,
    IDENTITY_HELD,
    NO_FORM,
    NOON,
    OTHER_TAB,
    TAB,
    URL,
    agent_names,
    overlapping_calls,
    post_form,
    read_field,
    report_fills,
    start_code_fill,
)
from code_filling import engine as engine  # fixture
from copilot_pages import copilot as click
from copilot_tab_asks import post_tab
from demo_cv import demo_cv_sources
from demo_profile import write_profile_without_cv_sources
from early_cv_runs import HEADLINE, TAILORING, Models, chrome_client
from fastapi.testclient import TestClient
from generated_letters import F1, F3, LETTER, judge_result, letter_result
from letters import padded
from pypdf import PdfReader
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from workday_pages import APPLY, JOB

from applai.agents import AgentError, AgentResult, AgentRunner, FailureKind, FakeBackend, Usage
from applai.control.supervisor import tick
from applai.models import NO_FIELD, Application, DraftAnswer, Label, Offer, Supervision

AT = NOON.replace(tzinfo=None)
HERE = {"Origin": "http://127.0.0.1"}  # applAI's own page
SITE = "https://careers.northwind.example"
FORM_READER_FORM = [NAME, CV]
WHY = "Pourquoi Northwind ?"  # FORM's question, field 5
WHY_TEXT = "J'ai construit la prévision des délais de livraison de 120 entrepôts."
EDITED = f"Madame, Monsieur,\n\n{F1} Northwind m'attire.\n\nCordialement,\nJeanne Dupont"
LETTER_FILE = read_field("Lettre de motivation", "file")
LETTER_BOX = read_field("Lettre de motivation", "textarea")
WRITTEN = [letter_result(*LETTER), judge_result(True, True, True)]
FLAGGED = [letter_result(*LETTER), judge_result(True, True, False)]
USAGE = Usage(model="claude-opus-5-5")


def _answered(field: int, text: str = WHY_TEXT) -> list[AgentResult]:
    """Drafting's run answering the field alone, then its judge's."""
    answers = {str(field): [{"text": text, "facts": ["F3"]}]}
    return [AgentResult(output={"answers": answers}, usage=USAGE), judge_result(True)]


def _client(tmp_path: Path, backend: FakeBackend, **pages: str) -> TestClient:
    app = chrome_app(tmp_path, backend, clock=lambda: NOON, pages=pages)
    return TestClient(app, base_url="http://127.0.0.1")


def _add(client: TestClient, url: str = URL) -> Any:
    text = "Northwind relie les entrepôts de ses clients et cherche un ingénieur données."
    pasted = {"title": "Data engineer", "company": "Northwind", "text": text}
    return client.post("/api/by-hand", json={"url": url, **pasted}, headers=HERE)


def _by_hand(client: TestClient, url: str = URL) -> int:
    added = _add(client, url)
    assert added.status_code == 201, added.text
    return added.json()["application_id"]


def _generate(client: TestClient, aid: int, label: str | None = None, lang: str = "fr") -> Any:
    kind = {"kind": "cover_letter"} if label is None else {"kind": "question", "label": label}
    body = kind | {"language": lang}
    return client.post(f"/api/applications/{aid}/generate", json=body, headers=HERE)


def _written(client: TestClient, aid: int, *labels: str | None, lang: str = "fr") -> None:
    for label in labels:
        generated = _generate(client, aid, label, lang)
        assert generated.status_code == 200, generated.text


def _edit(client: TestClient, aid: int, answer: DraftAnswer, text: str) -> int:
    url = f"/api/applications/{aid}/draft/{answer.id}"
    return client.post(url, json={"decision": "edit", "text": text}, headers=HERE).status_code


def _ask(client: TestClient, aid: int) -> int:
    return client.post(f"/api/applications/{aid}/resume", headers=HERE).status_code


def _resume(client: TestClient, aid: int, tab: int = TAB) -> None:
    assert _ask(client, aid) == 202
    posted = post_tab(client, aid, tab)
    assert posted.status_code == 202, posted.text


def _listed(client: TestClient) -> list[dict[str, Any]]:
    return client.get("/api/browser/code-fills", headers=EXTENSION).json()


def _texts(engine: Engine, aid: int) -> list[DraftAnswer]:
    with Session(engine) as session:
        query = select(DraftAnswer).where(DraftAnswer.application_id == aid)
        return list(session.scalars(query.order_by(DraftAnswer.id)))


def _places(engine: Engine, aid: int) -> list[tuple[int, str, str]]:
    """Each text's field, kind and status."""
    return [(t.field_index, t.kind, t.status) for t in _texts(engine, aid)]


def _labels(engine: Engine, aid: int) -> list[tuple[str, str]]:
    with Session(engine) as session:
        query = select(Label).where(Label.application_id == aid).order_by(Label.id)
        return [(label.level, label.decision) for label in session.scalars(query)]


def _shown(client: TestClient, aid: int) -> list[tuple[int, str]]:
    draft = client.get(f"/api/applications/{aid}/draft")
    assert draft.status_code == 200, draft.text
    return [(answer["field_index"], answer["kind"]) for answer in draft.json()["answers"]]


def _row(client: TestClient, aid: int) -> dict[str, Any]:
    board = client.get("/api/applications").json()
    return next(row for rows in board.values() for row in rows if row["id"] == aid)


def _planned(engine: Engine, aid: int) -> dict[int, Any]:
    """What the plan enters in each field past the identity's."""
    app = get_application(engine, aid)
    assert (app.state, app.draft_error, app.fill_error) == ("answers_checked", None, None)
    return {action["field"]: action["value"] for action in app.fill_plan or []}


def test_the_ask_keeps_it_by_hand_with_its_texts_and_its_screen(tmp_path: Path, engine: Engine):
    backend = Chrome(*WRITTEN)
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        before = _shown(client, aid), _row(client, aid)
        assert _ask(client, aid) == 202
        [listed] = _listed(client)
        pdf = client.get(f"/api/applications/{aid}/files/cover_letter")
        clicked = click(client, URL)  # the extension's button: only the tab asked for resumes it
        after = _shown(client, aid), _row(client, aid)

    app = get_application(engine, aid)
    assert (after, pdf.status_code) == (before, 200)
    assert (app.by_hand_at, app.copilot_at, app.resume_asked_at) == (AT, None, AT)
    # the offer's page, in a new tab
    assert listed == {"application_id": aid, "url": URL, "front": True, "tab_id": None}
    assert (clicked.status_code, clicked.json()["detail"]) == (409, "refused_by_hand")
    assert agent_names(backend) == ["drafting", "drafting_judge"]


def test_its_tab_makes_it_copilots_and_its_edited_letter_fills_the_slot_code_read(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*WRITTEN, *_answered(5))
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        assert _edit(client, aid, _texts(engine, aid)[0], EDITED) == 200
        _resume(client, aid)
        given = get_application(engine, aid)
        answer = post_form(client, aid, [*FORM, LETTER_BOX]).json()["answer"]

    assert (given.state, given.by_hand_at, given.by_hand_until) == ("created", None, AT)
    assert (given.copilot_at, given.copilot_tab_id, given.form_fields) == (AT, TAB, None)
    assert (given.copilot_language, given.copilot_photo) == ("fr", "auto")
    assert answer == "fill"
    planned = _planned(engine, aid)
    assert (planned[5], planned[6]) == (WHY_TEXT, EDITED)  # byte for byte
    drafting = [spec for spec in backend.specs if spec.name == "drafting"][-1]
    assert "cover_letter" not in drafting.json_schema["properties"]  # the question alone
    letter, question = _texts(engine, aid)
    assert (letter.field_index, letter.label, letter.status) == (6, LETTER_BOX["label"], "edited")
    assert question.status == "accepted"
    assert _labels(engine, aid) == [("answers", "edited")]  # the edit's, none at the gate


def test_an_offers_page_starts_the_url_step_then_follows_it_and_the_form_reader_reads_the_form(
    tmp_path: Path, engine: Engine
):
    offer, apply = f"{SITE}/annonces/7731", f"{SITE}/candidature/7731"
    reads = form_read(*FORM_READER_FORM, {**NAME, "label": "Lettre de motivation", "type": "file"})
    backend = Chrome(*WRITTEN, reads)
    with _client(tmp_path, backend, **{offer: f'<a href="{apply}">Postuler</a>'}) as client:
        aid = _by_hand(client, offer)
        _written(client, aid, None, lang="en")
        _resume(client, aid)
        first = post_form(client, aid, NO_FORM, url=offer).json()["answer"]
        followed = post_form(client, aid, NO_FORM, url=offer).json()
        read = post_form(client, aid, NO_FORM, url=apply).json()["answer"]
        pdf = client.get(f"/api/applications/{aid}/files/cover_letter")

    assert (first, followed["answer"], followed["url"], read) == ("wait", "follow", apply, "agent")
    assert _planned(engine, aid)[2] == "cover_letter"
    text = PdfReader(io.BytesIO(pdf.content)).pages[0].extract_text()
    assert "Dear Hiring Team," in text and F1 in " ".join(text.split())
    assert "Cover_letter_Jeanne_Dupont.pdf" in pdf.headers["content-disposition"]
    assert _places(engine, aid) == [(2, "cover_letter", "accepted")]
    assert agent_names(backend) == ["drafting", "drafting_judge", "form_reader"]  # none drafts


def test_a_question_generated_in_another_language_leaves_the_letter_in_its_own(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*WRITTEN, *_answered(1))
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        _written(client, aid, "Why us?", lang="en")
        _resume(client, aid)
        post_form(client, aid, [*FORM[:5], LETTER_FILE])
        pdf = client.get(f"/api/applications/{aid}/files/cover_letter")

    assert get_application(engine, aid).copilot_language == "fr"
    assert "Lettre_de_motivation" in pdf.headers["content-disposition"]


def _post_page(client: TestClient, aid: int, fields: list[dict[str, Any]]) -> str:
    return post_form(client, aid, fields, url=APPLY, send=False).json()["answer"]


@pytest.mark.parametrize("on_first", [False, True])
def test_a_slot_met_on_a_later_page_gets_the_letter_too_and_no_other_is_written(
    tmp_path: Path, engine: Engine, on_first: bool
):
    first = [*FORM[:4], LETTER_BOX] if on_first else FORM[:4]
    backend = Chrome(*WRITTEN)
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client, JOB)
        _written(client, aid, None)
        _resume(client, aid)
        assert _post_page(client, aid, first) == "fill"
        kept = _places(engine, aid)
        assert report_fills(client, aid, {i: "held" for i in range(len(first))}).is_success
        assert _post_page(client, aid, [LETTER_BOX]) == "wait"

    letter = _texts(engine, aid)[0].text
    at = [4, 5] if on_first else [4]
    assert kept == [
        (4 if on_first else NO_FIELD, "cover_letter", "accepted" if on_first else "pending")
    ]
    assert _places(engine, aid) == [(i, "cover_letter", "accepted") for i in at]
    assert [_planned(engine, aid)[i] for i in at] == [letter] * len(at)
    assert agent_names(backend) == ["drafting", "drafting_judge"]  # by hand's


def test_with_no_slot_the_letter_is_in_no_field_and_no_screen_gate_or_send_reads_it(
    tmp_path: Path, engine: Engine
):
    clean = AgentResult(output={"problems": []}, usage=USAGE)
    backend = Chrome(*FLAGGED, *_answered(5), clean)
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        _resume(client, aid)
        post_form(client, aid)
        letter = _texts(engine, aid)[0]
        shown = _shown(client, aid)
        remark = {"answer_id": letter.id, "passage": F1, "text": "trop plat"}
        rewritten = client.post(
            f"/api/applications/{aid}/rewrite", json={"remarks": [remark]}, headers=HERE
        )
        asked = client.post(f"/api/applications/{aid}/answers/{letter.id}/variants", headers=HERE)
        assert report_fills(client, aid, IDENTITY_HELD | {4: "held", 5: "held"}).is_success
        filled = get_application(engine, aid).state
        fields = [{"label": f["label"], "value": "x"} for f in FORM]
        sent = client.post(
            f"/api/browser/copilot/{aid}/sent", json={"fields": fields}, headers=EXTENSION
        )

    assert (filled, sent.status_code) == ("filled", 204)
    plan = get_application(engine, aid).fill_plan or []
    assert letter.text not in [action["value"] for action in plan]
    assert shown == [(5, "question")]
    assert (rewritten.status_code, asked.status_code) == (409, 409)
    review = next(spec for spec in backend.specs if spec.name == "review")
    assert F1 not in review.input
    kept = _texts(engine, aid)[0]
    assert (kept.field_index, kept.status, kept.text) == (NO_FIELD, "pending", letter.text)
    assert _labels(engine, aid).count(("answers", "edited")) == 1  # the question's, at the send


def test_answers_reopened_neither_show_nor_flag_a_letter_in_no_field(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*FLAGGED)
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        _resume(client, aid)
        post_form(client, aid, FORM[:5])
        reopened = client.post(f"/api/applications/{aid}/reopen-answers", headers=HERE)
        shown, row = _shown(client, aid), _row(client, aid)
        tick(engine, tmp_path, AgentRunner(backend), lambda: NOON)

    assert (reopened.status_code, shown) == (204, [])
    assert (row["state"], row["cause"]) == ("drafted", None)
    with Session(engine) as session:
        assert session.scalars(select(Supervision)).all() == []


def _short_letter(words: int, *texts: str) -> AgentResult:
    letter = padded([[{"text": text, "facts": ["F1"]}] for text in texts], words)
    return AgentResult(output={"answers": {}, "formal": False, "cover_letter": letter}, usage=USAGE)


@pytest.mark.parametrize("room", [0, -1])  # as long as the letter, or one character short
def test_a_box_shorter_than_the_letter_gets_one_drafted_and_the_letter_is_never_cut(
    tmp_path: Path, engine: Engine, room: int
):
    backend = Chrome(*WRITTEN, _short_letter(230, *LETTER), judge_result(True, True, True))
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        text = _texts(engine, aid)[0].text
        _resume(client, aid)
        post_form(client, aid, [*FORM[:5], {**LETTER_BOX, "max_chars": len(text) + room}])

    planned = _planned(engine, aid)[5]
    if room == 0:
        assert (planned, _places(engine, aid)) == (text, [(5, "cover_letter", "accepted")])
        return
    assert len(planned) < len(text) and planned != text[: len(planned)]
    kept, drafted = _texts(engine, aid)
    assert (kept.field_index, kept.text, kept.status) == (NO_FIELD, text, "pending")
    assert (drafted.field_index, drafted.text) == (5, planned)


def test_a_box_far_too_short_gets_a_letter_within_it_and_one_over_it_is_refused_then_retried(
    tmp_path: Path, engine: Engine
):
    limit = 500
    backend = Chrome(*WRITTEN, _short_letter(90, F1), _short_letter(55, F1), judge_result(True))
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        text = _texts(engine, aid)[0].text
        _resume(client, aid)
        post_form(client, aid, [*FORM[:5], {**LETTER_BOX, "max_chars": limit}])
        failed, cause = get_application(engine, aid), _row(client, aid)["cause"]
        kept = [(t.field_index, t.text) for t in _texts(engine, aid)]
        assert client.post(f"/api/applications/{aid}/draft", headers=HERE).status_code == 202

    assert (failed.state, failed.fill_plan, cause["code"]) == ("form_captured", None, "step_failed")
    assert f"more than {limit}" in (failed.draft_error or "")
    assert kept == [(NO_FIELD, text)]
    letter = _planned(engine, aid)[5]
    assert F1 in letter and len(letter) <= limit
    assert [t.text for t in _texts(engine, aid)] == [text, letter]
    spec = [spec for spec in backend.specs if spec.name == "drafting"][-1]
    asked = json.loads(spec.input)["cover_letter"]["max_chars"]  # its greeting and sign-off off
    assert limit - 150 < asked < limit - len("Madame, Monsieur,")
    assert "max_chars, when cover_letter has it" in spec.system_prompt


def _question(label: str, kind: str = "textarea") -> dict[str, Any]:
    return read_field(label, kind)


ELSEWHERE = _question("Quel projet vous a le plus appris ?")


@pytest.mark.parametrize(
    ("written", "fields", "at"),
    [
        ([WHY], [_question(WHY)], 5),
        ([WHY], [_question("POURQUOI  Northwind ?")], 5),  # noqa: RUF001 - a no-break space
        ([WHY], [_question(WHY, "text")], 5),
        ([WHY], [ELSEWHERE, _question(WHY)], 6),
        ([WHY], [ELSEWHERE], None),
        ([WHY], [_question(f"{WHY} (en une phrase)")], None),
        ([WHY], [_question(WHY), _question(WHY)], None),
        ([WHY], [_question(WHY), _question(WHY, "checkbox")], None),
        ([WHY], [{**_question(WHY), "section": "Expérience"}], None),
        ([WHY, WHY.upper()], [_question(WHY)], None),  # which one is not said
    ],
)
def test_an_answer_goes_to_the_only_field_with_its_label_else_to_none_and_stays_stored(
    tmp_path: Path, engine: Engine, written: list[str], fields: list[dict[str, Any]], at: int | None
):
    byhand = [run for i in range(len(written)) for run in _answered(i, F3)]
    form = [*FORM[:5], *fields]
    boxes = [i for i, f in enumerate(form) if f["type"] in ("text", "textarea") and i > 4]
    left = [i for i in boxes if i != at and form[i]["section"] is None]
    answers = {str(i): [{"text": WHY_TEXT, "facts": ["F3"]}] for i in left}
    drafted = AgentResult(output={"answers": answers}, usage=USAGE)
    backend = Chrome(*byhand, *([drafted, judge_result(*[True] * len(left))] if left else []))
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, *written)
        _resume(client, aid)
        post_form(client, aid, form)

    planned = _planned(engine, aid)
    assert {i: planned[i] for i in left} == dict.fromkeys(left, WHY_TEXT)
    kept = _texts(engine, aid)[: len(written)]
    assert [(t.field_index, t.text) for t in kept] == [
        (NO_FIELD if at is None else at, F3) for _ in written
    ]
    assert at is None or planned[at] == F3


def test_a_text_the_candidate_rejected_is_put_in_no_field_and_drafting_writes_another(
    tmp_path: Path, engine: Engine
):
    down = AgentError("drafting", FailureKind.TIMEOUT)
    backend = Chrome(*_answered(0, F3), down, *_answered(5))
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, WHY)
        url = f"/api/applications/{aid}/draft/{_texts(engine, aid)[0].id}"
        body = {"decision": "reject", "reason": "hors sujet"}
        assert client.post(url, json=body, headers=HERE).status_code == 502
        _resume(client, aid)
        post_form(client, aid)

    assert _planned(engine, aid)[5] == WHY_TEXT
    assert _places(engine, aid)[0] == (NO_FIELD, "question", "rejected")


def test_between_the_tab_and_the_read_no_screen_shows_the_letter_and_none_fails(
    tmp_path: Path, engine: Engine
):
    failed = AgentError("drafting", FailureKind.TIMEOUT)
    with _client(tmp_path, Chrome(*WRITTEN, failed)) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        assert _generate(client, aid, WHY).status_code == 502  # by hand's error, not copilot's
        [letter] = _texts(engine, aid)
        _resume(client, aid)
        shown, row = _shown(client, aid), _row(client, aid)
        status = client.get("/api/browser/copilot", params={"url": URL}, headers=EXTENSION).json()
        page = f"/api/applications/{aid}"
        remark = {"answer_id": letter.id, "passage": F1, "text": "trop plat"}
        late = [  # a page of by hand's still open
            _generate(client, aid).status_code,
            _edit(client, aid, letter, EDITED),
            client.post(f"{page}/rewrite", json={"remarks": [remark]}, headers=HERE).status_code,
            client.post(f"{page}/answers/{letter.id}/variants", headers=HERE).status_code,
            client.get(f"{page}/files/cover_letter").status_code,
        ]

    assert (shown, row["by_hand_at"], row["cause"], row["draft_error"]) == ([], None, None, None)
    files = [file["slot"] for file in status["files"]]
    assert (status["state"], status["failed"], files) == ("created", None, ["cv"])
    assert late == [409, 409, 409, 409, 404]
    [kept] = _texts(engine, aid)
    assert (kept.field_index, kept.text, kept.edited_text) == (NO_FIELD, letter.text, None)


@pytest.mark.parametrize("again", [False, True])  # generated, or drafted again once rejected
def test_while_a_text_is_written_the_tab_waits_and_nothing_is_lost(
    tmp_path: Path, engine: Engine, again: bool
):
    seen: list[Any] = []

    class Writing(Chrome):
        during: Callable[[], None] | None = None

        def run(self, spec: Any) -> AgentResult:
            during, self.during = self.during, None
            if during is not None:
                during()
            return super().run(spec)

    def while_it_runs() -> None:
        seen.extend([_ask(client, aid), _listed(client), post_tab(client, aid).status_code])

    texts = [*WRITTEN, *WRITTEN] if again else WRITTEN
    backend = Writing(*texts)
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        if again:
            _written(client, aid, None)
        backend.during = while_it_runs
        if again:
            url = f"/api/applications/{aid}/draft/{_texts(engine, aid)[0].id}"
            body = {"decision": "reject", "reason": "trop plat"}
            assert client.post(url, json=body, headers=HERE).status_code == 200
        else:
            _written(client, aid, None)
        after = [row["application_id"] for row in _listed(client)]
        posted = post_tab(client, aid).status_code

    assert (seen, after, posted) == ([202, [], 409], [aid], 202)
    assert _places(engine, aid) == [(NO_FIELD, "cover_letter", "pending")]


def test_of_two_tabs_posted_at_once_one_wins_and_the_letter_is_there_once(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome(*WRITTEN)) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        assert _ask(client, aid) == 202
        both = overlapping_calls(
            client, lambda: post_tab(client, aid), lambda: post_tab(client, aid, OTHER_TAB)
        )
        won = get_application(engine, aid).copilot_tab_id
        post_form(client, aid, [*FORM[:5], LETTER_BOX], tab=cast(int, won))
        late = post_tab(client, aid, OTHER_TAB if won == TAB else TAB).status_code

    assert (sorted(answer.status_code for answer in both), late) == ([202, 409], 409)
    assert _places(engine, aid) == [(5, "cover_letter", "accepted")]


def test_a_letter_asked_for_as_the_tab_is_posted_is_written_first_or_refused_before_any_run(
    tmp_path: Path, engine: Engine
):
    backend = Chrome(*WRITTEN)
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        assert _ask(client, aid) == 202
        generated, posted = overlapping_calls(
            client, lambda: _generate(client, aid), lambda: post_tab(client, aid)
        )
        if posted.status_code == 409:
            posted = post_tab(client, aid)

    assert posted.status_code == 202
    stored = [(NO_FIELD, "cover_letter", "pending")] if generated.status_code == 200 else []
    assert generated.status_code in (200, 409)
    assert (_places(engine, aid), len(backend.specs)) == (stored, 2 * len(stored))


def test_a_drafting_that_fails_keeps_the_letter_in_its_slot_and_a_retry_writes_the_rest(
    tmp_path: Path, engine: Engine
):
    down = AgentError("drafting", FailureKind.TIMEOUT)
    backend = Chrome(*WRITTEN, down, *_answered(5))
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client)
        _written(client, aid, None)
        _resume(client, aid)
        post_form(client, aid, [*FORM, LETTER_BOX])
        failed, cause = get_application(engine, aid), _row(client, aid)["cause"]
        placed = _places(engine, aid)
        assert client.post(f"/api/applications/{aid}/draft", headers=HERE).status_code == 202

    assert (failed.state, failed.fill_plan, cause["code"]) == ("form_captured", None, "step_failed")
    assert "timeout" in (failed.draft_error or "")
    assert placed == [(6, "cover_letter", "pending")]
    assert _planned(engine, aid)[6] == _texts(engine, aid)[0].text
    assert _places(engine, aid) == [(6, "cover_letter", "accepted"), (5, "question", "accepted")]


def _other(engine: Engine) -> int:
    """Another application, to the same form."""
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=URL, title="Data engineer", company="Northwind")
        offer.state = "accepted"
        session.add(offer)
        session.flush()
        other = Application(user_id=1, offer_id=offer.id, state="drafted")
        session.add(other)
        session.flush()
        return other.id


def test_a_form_that_is_another_applications_drops_it_with_its_letter_and_a_rescue_places_it(
    tmp_path: Path, engine: Engine
):
    slot = {**NAME, "label": "Lettre de motivation", "type": "textarea"}
    reads = [form_read(*FORM_READER_FORM, slot), form_read(*FORM_READER_FORM)]
    backend = Chrome(*WRITTEN, *reads)
    with _client(tmp_path, backend) as client:
        aid = _by_hand(client, f"{SITE}/annonces/7731")
        _written(client, aid, None)
        kept = _other(engine)
        _resume(client, aid)
        assert post_form(client, aid).json()["answer"] == "done"
        dropped, texts = get_application(engine, aid), _places(engine, aid)
        drop = {"reasons": ["salary"]}
        assert client.post(f"/api/applications/{kept}/drop", json=drop, headers=HERE).is_success
        assert client.post(f"/api/applications/{aid}/rescue", headers=HERE).status_code == 204
        read, again = _shown(client, aid), _add(client, f"{SITE}/annonces/7731").status_code
        letter = _texts(engine, aid)[0].text
        reread = client.post(f"/api/applications/{aid}/read-again", headers=HERE)

    assert (dropped.state, dropped.duplicate_of_id) == ("dropped", kept)
    assert texts == [(NO_FIELD, "cover_letter", "pending")]
    assert (read, again) == ([(2, "cover_letter")], 409)  # for good: not by hand again
    assert get_application(engine, aid).by_hand_at is None
    assert reread.status_code == 202  # a form with no slot for it now: it stays stored
    assert [(t.field_index, t.text) for t in _texts(engine, aid)] == [(NO_FIELD, letter)]


@pytest.mark.parametrize("room", [0, -1])  # as long as the letter, or one character short
def test_a_form_read_again_with_a_box_shorter_than_the_letter_keeps_it_stored_and_drafts_one(
    tmp_path: Path, engine: Engine, room: int
):
    slot = {**NAME, "label": "Lettre de motivation", "type": "textarea"}
    limited = {**slot, "max_chars": len(EDITED) + room}
    drafted = [_short_letter(1, F1), judge_result(True)] if room else []
    reads = [form_read(*FORM_READER_FORM, box) for box in (slot, limited)]
    with _client(tmp_path, Chrome(*WRITTEN, *reads, *drafted)) as client:
        aid = _by_hand(client, f"{SITE}/annonces/7731")
        _written(client, aid, None)
        assert _edit(client, aid, _texts(engine, aid)[0], EDITED) == 200
        kept = _other(engine)
        _resume(client, aid)
        assert post_form(client, aid).json()["answer"] == "done"
        drop = {"reasons": ["salary"]}
        assert client.post(f"/api/applications/{kept}/drop", json=drop, headers=HERE).is_success
        assert client.post(f"/api/applications/{aid}/rescue", headers=HERE).status_code == 204
        assert [text.field_index for text in _texts(engine, aid)] == [2]
        reread = client.post(f"/api/applications/{aid}/read-again", headers=HERE)
        shown = _shown(client, aid)

    assert (reread.status_code, shown) == (202, [(2, "cover_letter")])
    letter, *others = _texts(engine, aid)
    assert (letter.field_index, letter.edited_text) == (NO_FIELD if room else 2, EDITED)
    assert [(text.field_index, text.text) for text in others] == ([(2, F1)] if room else [])


@pytest.mark.parametrize("texts", [0, 1])
@pytest.mark.parametrize("closed", [False, True])
def test_it_stays_copilots_its_tab_closed_or_not_and_its_url_added_again_is_refused(
    tmp_path: Path, engine: Engine, texts: int, closed: bool
):
    with _client(tmp_path, Chrome(*WRITTEN)) as client:
        aid = _by_hand(client)
        _written(client, aid, *[None] * texts)
        _resume(client, aid)
        if closed:
            post_form(client, aid, NO_FORM)  # its first read locks the tab
            gone = f"/api/browser/locks/{aid}/failure"
            assert client.post(gone, json={"tab_id": TAB}, headers=EXTENSION).status_code == 204
            assert get_application(engine, aid).copilot_tab_id is None
        refused = _add(client)
        assert _ask(client, aid) == 202
        assert post_tab(client, aid, OTHER_TAB).status_code == 202

    named = refused.json()["detail"]["taken"]
    assert (refused.status_code, named["application_id"], named["state"]) == (409, aid, "created")
    app = get_application(engine, aid)
    assert (app.by_hand_at, app.copilot_at, app.copilot_tab_id) == (None, AT, OTHER_TAB)
    assert _places(engine, aid) == [(NO_FIELD, "cover_letter", "pending")] * texts


def test_added_by_hand_after_an_ask_the_ask_ends_and_the_tab_copilot_had_resumes_it(
    tmp_path: Path, engine: Engine
):
    with _client(tmp_path, Chrome(*WRITTEN)) as client:
        aid = start_code_fill(client)
        assert _ask(client, aid) == 202
        assert _by_hand(client) == aid
        listed, late = _listed(client), post_tab(client, aid).status_code
        _written(client, aid, None)
        assert _ask(client, aid) == 202
        [again] = _listed(client)
        assert post_tab(client, aid).status_code == 202
        post_form(client, aid, [*FORM[:5], LETTER_BOX])

    assert (listed, late) == ([], 409)
    assert again["tab_id"] is None  # a new tab opens: that one has no lock to read its form under
    assert _places(engine, aid) == [(5, "cover_letter", "accepted")]


@pytest.mark.parametrize(
    ("tailored", "checked", "title", "suffix"),
    [
        (False, None, HEADLINE, False),  # tailored once the tab is given
        (True, None, "Ingénieure données", False),
        (False, ("fr", "permanent"), "Ingénieure analytique", False),
        (True, ("fr", "permanent"), "Ingénieure analytique", False),  # checked since tailored
        (False, ("fr", "internship"), "Ingénieure analytique", True),  # not the offer's contract
        (False, ("en", "permanent"), HEADLINE, False),  # not the application's language
    ],
)
def test_a_cv_already_made_is_kept_and_with_none_one_is_tailored(
    tmp_path: Path,
    engine: Engine,
    tailored: bool,
    checked: tuple[str, str] | None,
    title: str,
    suffix: bool,
):
    write_profile_without_cv_sources(tmp_path)  # its CV sources in place of its fixed CV
    demo_cv_sources(tmp_path, "fr", "en")
    backend = Models()
    backend.results["review"] = deque([AgentResult(output={"problems": []}, usage=USAGE)])
    with chrome_client(tmp_path, backend) as client:
        aid = _by_hand(client)
        if tailored:  # on copilot, before it was by hand
            with Session(engine) as session, session.begin():
                app = session.get_one(Application, aid)
                app.cv_headline, app.cv_photo = "Ingénieure données", "without"
        if checked:
            lang, contract = checked
            choice = {"title": "Ingénieure analytique", "contract": contract, "photo": False}
            checks = f"/api/applications/{aid}/check"
            assert client.post(checks, json={**choice, "lang": lang}, headers=HERE).is_success
        _resume(client, aid)
        post_form(client, aid)
        cv = client.get(f"/api/applications/{aid}/files/cv")

    assert backend.names.count(TAILORING) == (title == HEADLINE)
    app = get_application(engine, aid)
    assert (app.cv_headline, app.cv_photo, app.cv_error) == (title, "without", None)
    text = " ".join(PdfReader(io.BytesIO(cv.content)).pages[0].extract_text().split()).lower()
    assert title.lower() in text
    assert ("stage 6 mois" in text) == suffix
