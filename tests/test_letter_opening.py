"""A cover letter is written for its offer (#1493): Drafting is told how the candidate's other
letters open, and a letter that still opens like one says so before it is sent. It opens on a
company fact when the application has any (#1495), else it says its opening is weaker. In the real
app on a real database; the models are mocked."""

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from fast_apply_forms import application_of, fast_applying, result
from fastapi.testclient import TestClient
from generated_letters import ASK_LETTER, F1, F3, NOON
from helpers import client_with
from letters import padded
from sqlalchemy import Engine, select, update
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, AgentSpec, FakeBackend
from applai.models import AgentRun, Application, DraftAnswer, Offer
from applai.pipeline.drafting import draft_application
from applai.profile import load_profile
from applai.texts.draft.answer import paragraphed, rendered

REUSED = "judge_answer:opening_reused"
FLAG = {"sentence": None, "reason": "opening_reused"}
WEAKER = "judge_answer:opening_from_offer"
UNCITED = "judge_answer:opening_without_company_fact"
TAKEN = "Ce qui m'attire chez vous, c'est la précision de vos prévisions."
FRESH = "Vos tournées doivent partir à l'heure chaque matin."
LETTER_FIELD = {"label": "Lettre de motivation", "type": "textarea", "required": True}
JOIN = "Je veux rejoindre Pivoine Analytics."


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    return candidate_dir


def _body(opening: str, words: int = 270, cited: str = "F1") -> list[list[dict[str, Any]]]:
    """A letter's body of 4 sentences, the first one opening, citing cited."""
    paragraphs = [[(opening, cited), (JOIN, "F1")], [(F3, "F3")], [(F1, "F1")]]
    return padded([[{"text": t, "facts": [f]} for t, f in p] for p in paragraphs], words)


def _judged(sentences: int = 4) -> AgentResult:
    return result({"verdicts": [{"supported": True, "reason": None}] * sentences})


def _run(opening: str, words: int = 270, cited: str = "F1") -> list[AgentResult]:
    """Drafting's run writing a letter, then its judge's."""
    letter = _body(opening, words, cited)
    return [result({"answers": {}, "formal": False, "cover_letter": letter}), _judged()]


def _text(opening: str, words: int = 270) -> str:
    body = rendered(paragraphed(_body(opening, words)))
    return f"Madame, Monsieur,\n\n{body}\n\nCordialement,\nJeanne Dupont"


def _application(engine: Engine, state: str = "form_captured", **values: Any) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1,
            url=f"https://jobs.example.org/pivoine/{uuid4()}",
            title="Data engineer",
            company="Pivoine Analytics",
            state="accepted",
            description="Pivoine Analytics suit les prêts.",
        )
        session.add(offer)
        session.flush()
        application = Application(
            user_id=1, offer_id=offer.id, state=state, form_fields=[LETTER_FIELD], **values
        )
        session.add(application)
        session.flush()
        return application.id


def _stored(engine: Engine, text: str, state: str = "sent", words: int = 270, **more: Any) -> int:
    """An application whose letter is text, or opens with it when it is one sentence."""
    aid = _application(engine, state, company_facts=more.pop("company_facts", None))
    row = {
        "kind": "cover_letter",
        "judge_issues": [],
        "sentences": paragraphed(_body(text, words)),
        "text": _text(text, words) if text.count(".") == 1 else text,
        **more,
    }
    with Session(engine) as session, session.begin():
        session.add(DraftAnswer(user_id=1, application_id=aid, field_index=0, label="L", **row))
    return aid


def _letter(engine: Engine, aid: int) -> DraftAnswer:
    with Session(engine) as session:
        return session.scalars(select(DraftAnswer).filter_by(application_id=aid)).one()


def _warnings(client: TestClient, aid: int) -> list[str]:
    [letter] = client.get(f"/api/applications/{aid}/draft").json()["answers"]
    return letter["warnings"]


def _ask(client: TestClient, engine: Engine, aid: int, path: str) -> int:
    """Have the application's letter written by one of the paths that write one; the status."""
    url = f"/api/applications/{aid}"
    if path in ("first", "by_hand"):
        ask = ("draft", None) if path == "first" else ("generate", ASK_LETTER)
        return client.post(f"{url}/{ask[0]}", json=ask[1]).status_code
    letter = _letter(engine, aid)
    passage = {"answer_id": letter.id, "passage": letter.sentences[0]["text"], "text": "autre"}
    asks: dict[str, tuple[str, dict[str, Any]]] = {
        "reject": (f"draft/{letter.id}", {"decision": "reject", "reason": "Trop plat."}),
        "rewrite": ("rewrite", {"instruction": "plus direct"}),
        "passage": ("rewrite", {"remarks": [passage | {"only_passage": True}]}),
        "short": (f"draft/{letter.id}/short", {}),
        "variant": (f"answers/{letter.id}/variants", {}),
    }
    status = client.post(f"{url}/{asks[path][0]}", json=asks[path][1]).status_code
    if path == "variant":
        assert status == 200
        status = client.post(f"{url}/answers/{letter.id}/variants/0").status_code
    return status


def _answers_of(path: str, opening: str, cited: str = "F1") -> list[AgentResult]:
    """What the models answer on that path, the letter opening with opening, citing cited."""
    if path == "passage":
        return [result({"answers": {"0": [{"text": opening, "facts": [cited]}]}}), _judged()]
    if path == "variant":
        versions = [_body(text, cited=cited) for text in (opening, "Une autre.", "Encore une.")]
        return [result({"variants": versions}), _judged(12)]
    return _run(opening, 175 if path == "short" else 270, cited)


PATHS = ["first", "by_hand", "reject", "rewrite", "passage", "short", "variant"]


@pytest.mark.parametrize("reused", [True, False], ids=["reused", "written-anew"])
@pytest.mark.parametrize("path", PATHS)
def test_each_path_that_writes_a_letter_is_sent_the_other_openings_and_flags_one_reused_again(
    data_dir: Path, engine: Engine, path: str, reused: bool
):
    _stored(engine, TAKEN)
    if path in ("first", "by_hand"):
        aid = _application(engine, by_hand_at=NOON if path == "by_hand" else None)
    else:  # flagged before when written anew now: the flag goes; clean before when reused now
        before, flags = (FRESH, []) if reused else (TAKEN, [FLAG])
        aid = _stored(engine, before, "drafted", judge_issues=flags)
    backend = FakeBackend(_answers_of(path, TAKEN if reused else "Livrer juste, chaque matin."))

    with client_with(data_dir, backend) as client:
        assert _ask(client, engine, aid, path) in (200, 202)
        warnings = _warnings(client, aid)

    assert warnings == ([REUSED, WEAKER] if reused else [WEAKER])
    sent = json.loads(backend.specs[0].input)
    assert sent["openings"] == [TAKEN]  # not its own earlier version
    assert "Never open the cover_letter like one of them" in backend.specs[0].system_prompt


def test_drafting_receives_the_last_10_openings_newest_first_the_edited_text_without_its_greeting(
    data_dir: Path, engine: Engine
):
    for n in range(11):
        _stored(engine, f"Ouverture {n}.")
    edited = "Bonjour Madame Martin,\n\nMa propre\nouverture\N{NO-BREAK SPACE}! Puis la suite."
    _stored(engine, "Jamais envoyée.", edited_text=edited)
    aid = _application(engine)
    backend = FakeBackend(_run(FRESH))

    with client_with(data_dir, backend) as client:
        assert _ask(client, engine, aid, "first") == 202

    openings = ["Ma propre ouverture !", *(f"Ouverture {n}." for n in range(10, 1, -1))]
    assert json.loads(backend.specs[0].input)["openings"] == openings


def test_with_no_other_letter_or_for_a_question_alone_drafting_receives_no_openings(
    data_dir: Path, engine: Engine
):
    first, question = _application(engine), _application(engine)
    with Session(engine) as session, session.begin():
        why = {"label": "Pourquoi nous ?", "type": "textarea", "required": True}
        session.execute(
            update(Application).where(Application.id == question).values(form_fields=[why])
        )
    answer = result({"answers": {"0": [{"text": F1, "facts": ["F1"]}]}})
    backend = FakeBackend([*_run(FRESH), answer, _judged(1)])

    with client_with(data_dir, backend) as client:
        for aid in (first, question):
            assert _ask(client, engine, aid, "first") == 202

    assert ["openings" in json.loads(spec.input) for spec in backend.specs[::2]] == [False, False]


BASE = "Le suivi des prêts me passionne."
# Other capitals, accents, spaces and marks, and a curly apostrophe.
FOLDED = (
    "CE QUI M\N{RIGHT SINGLE QUOTATION MARK}ATTIRE\nchez vous : c'est la precision"
    " de vos prévisions\N{NO-BREAK SPACE}!"
)


@pytest.mark.parametrize(
    ("other", "opening", "reused"),
    [
        ({"text": TAKEN}, FOLDED, True),
        ({"text": FRESH, "edited_text": f"Bonjour,\n{TAKEN} Et la suite."}, TAKEN, True),
        ({"text": "Une autre."}, BASE, True),  # the base letter's
        ({"text": TAKEN, "edited_text": f"{FRESH} {TAKEN}"}, TAKEN, False),  # no longer its first
        ({"text": TAKEN}, "Ce qui m'attire chez vous, c'est la précision.", False),
        ({"text": TAKEN, "kind": "question"}, TAKEN, False),  # an answer, not a letter
        ({"text": TAKEN, "user_id": 2}, TAKEN, False),
        ({"text": ""}, FRESH, False),
    ],
    ids=[
        "folded",
        "edited",
        "base-letter",
        "edited-away",
        "same-start",
        "answer",
        "another-user",
        "empty",
    ],
)
def test_a_letter_is_flagged_only_when_its_whole_first_sentence_is_another_letters(
    data_dir: Path, engine: Engine, other: dict[str, Any], opening: str, reused: bool
):
    (data_dir / "letter").mkdir()
    (data_dir / "letter" / "cover_letter_fr.md").write_text(f"Madame,\n\n{BASE} Puis.")
    with Session(engine) as session, session.begin():
        values: dict[str, Any] = {"kind": "cover_letter", "sentences": [], "user_id": 1, **other}
        session.add(
            DraftAnswer(application_id=_application(engine), field_index=0, label="L", **values)
        )
    aid = _application(engine)

    with client_with(data_dir, FakeBackend(_run(opening))) as client:
        assert _ask(client, engine, aid, "first") == 202
        assert _warnings(client, aid) == ([REUSED, WEAKER] if reused else [WEAKER])


def test_a_reused_opening_stays_through_the_candidates_edit_and_never_blocks_the_gate(
    data_dir: Path, engine: Engine
):
    _stored(engine, TAKEN)
    aid = _application(engine)

    with client_with(data_dir, FakeBackend(_run(TAKEN))) as client:
        _ask(client, engine, aid, "first")
        url = f"/api/applications/{aid}"
        body = {"decision": "edit", "text": "Ma lettre."}  # no length asked of the candidate's
        edited = client.post(f"{url}/draft/{_letter(engine, aid).id}", json=body)
        warnings = _warnings(client, aid)
        checked = client.post(f"{url}/answers-checked")

    assert (edited.status_code, warnings, checked.status_code) == (200, [REUSED, WEAKER], 204)
    assert application_of(engine, aid).state == "answers_checked"


def test_a_letter_the_judge_did_not_read_stays_not_judged_whatever_its_opening(
    data_dir: Path, engine: Engine
):
    _stored(engine, TAKEN)
    aid = _application(engine)

    with client_with(data_dir, FakeBackend([_run(TAKEN)[0], _judged(0)])) as client:
        _ask(client, engine, aid, "first")
        assert _warnings(client, aid) == ["not_judged"]


def test_a_reused_opening_stops_fast_apply_at_the_answers_gate(data_dir: Path, engine: Engine):
    _stored(engine, TAKEN)
    aid = fast_applying(engine, "form_captured", form_fields=[LETTER_FIELD])

    runner = AgentRunner(FakeBackend(_run(TAKEN)))
    draft_application(runner, engine, aid, load_profile(data_dir), data_dir)

    application = application_of(engine, aid)
    assert (application.state, application.fast_apply_stopped) == ("drafted", "judge_warning")
    assert application.send_authorized_at is None


class Together(FakeBackend):
    """The models of one run, whose judge waits for the other run's before it answers."""

    def __init__(self, results: list[AgentResult], barrier: threading.Barrier) -> None:
        super().__init__(results)
        self.barrier = barrier

    def run(self, spec: AgentSpec) -> AgentResult:
        if spec.name == "drafting_judge":
            self.barrier.wait(10)
        return super().run(spec)


def test_two_letters_drafted_at_once_with_one_opening_are_both_kept_and_the_second_is_flagged(
    data_dir: Path, engine: Engine
):
    ids, barrier = [_application(engine), _application(engine)], threading.Barrier(2)
    profile = load_profile(data_dir)

    def draft(aid: int) -> None:  # neither letter is stored while either is judged
        draft_application(AgentRunner(Together(_run(TAKEN), barrier)), engine, aid, profile)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(draft, ids))

    letters = [_letter(engine, aid) for aid in ids]
    assert [letter.text for letter in letters] == [_text(TAKEN)] * 2
    assert sorted((letter.judge_issues or []).count(FLAG) for letter in letters) == [0, 1]


def test_a_variant_picked_after_another_letter_took_its_opening_is_flagged(
    data_dir: Path, engine: Engine
):
    aid = _stored(engine, FRESH, "drafted")
    url = f"/api/applications/{aid}/answers/{_letter(engine, aid).id}/variants"

    with client_with(data_dir, FakeBackend(_answers_of("variant", TAKEN))) as client:
        asked = client.post(url, json={}).json()
        _stored(engine, TAKEN)
        assert client.post(f"{url}/0").status_code == 200
        assert (asked[0]["warnings"], _warnings(client, aid)) == ([WEAKER], [REUSED, WEAKER])


@pytest.mark.parametrize(
    ("words", "edited", "status"),
    [(135, False, 200), (300, False, 200), (134, False, 502), (301, False, 502), (40, True, 200)],
)
def test_a_letter_with_a_passage_adjusted_has_135_to_300_words_unless_the_candidate_edited_it(
    data_dir: Path, engine: Engine, words: int, edited: bool, status: int
):
    """135 to 224 words: a short letter, or one drafted before the range was 250 to 300."""
    long = {"edited_text": _text(FRESH, words)} if edited else {}
    aid = _stored(engine, FRESH, "drafted", words, **long)
    before = _letter(engine, aid).text
    same_length = "Vos camions doivent partir à l'heure chaque matin."
    results = _answers_of("passage", same_length)

    with client_with(data_dir, FakeBackend([*results, *results])) as client:
        assert _ask(client, engine, aid, "passage") == status
        error = client.get(f"/api/applications/{aid}/draft").json()["draft_error"]

    text = _letter(engine, aid).text
    if status == 200:
        assert (text, error) == (_text(same_length, words), None)
        return
    refusal = f"Drafting refused: the cover letter has {words} words, not 135 to 300."
    assert (text, error) == (before, refusal)
    with Session(engine) as session:
        assert session.scalars(select(AgentRun.outcome)).all() == ["letter_structure"]


def test_the_prompt_asks_for_250_to_300_words_an_opening_and_an_ending_of_the_offers_own(
    data_dir: Path, engine: Engine
):
    backend = FakeBackend(_run(FRESH))
    with client_with(data_dir, backend) as client:
        _ask(client, engine, _application(engine), "first")

    prompt = " ".join(backend.specs[0].system_prompt.split())
    assert "250 to 300 words in all, never over 300" in prompt and "200 to 250" not in prompt
    assert "one precise mission of the offer" in prompt
    assert "the offer's first two needs" in prompt
    assert "Never take its opening, its ending or what it says of clients" in prompt
    assert "Speak of clients only when the offer puts the job in contact with them" in prompt


def test_drafting_is_asked_for_a_letter_in_4_paragraphs_and_all_4_are_stored(
    data_dir: Path, engine: Engine
):
    aid = _application(engine)
    body = padded([[{"text": f"{JOIN} {n}", "facts": ["F1"]}] for n in range(4)])
    letter = result({"answers": {}, "formal": False, "cover_letter": body})
    backend = FakeBackend([letter, _judged()])

    draft_application(AgentRunner(backend), engine, aid, load_profile(data_dir))

    stored = _letter(engine, aid)
    assert [s["paragraph"] for s in stored.sentences] == [0, 1, 2, 3]
    assert len(stored.text.split("\n\n")) == 6  # with the greeting and the sign-off
    prompt = " ".join(backend.specs[0].system_prompt.split())
    assert "the letter's body as 4 paragraphs" in prompt and "3 paragraphs when" in prompt


MODEL = "Votre modèle prévoit l'affluence de 40 bibliothèques, et ce projet me plaît."
COMPANY_FACTS = [
    {
        "text": "Pivoine Analytics prévoit l'affluence de 40 bibliothèques.",
        "quote": "Notre modèle prévoit l'affluence de 40 bibliothèques, chaque matin.",
        "url": "https://www.pivoine.example.org/clients",
    },
    {
        "text": "Pivoine Analytics publie son catalogue de données.",
        "quote": "Notre catalogue de données est ouvert à tous.",
        "url": "https://www.pivoine.example.org/catalogue",
    },
]
SENT_FACTS = [
    {"id": f"C{n}", "text": fact["text"], "quote": fact["quote"]}
    for n, fact in enumerate(COMPANY_FACTS, 1)
]


def _to_write(engine: Engine, path: str, facts: Any, flags: tuple[str, ...] = ()) -> int:
    """An application whose letter that path writes, over an earlier one with these flags."""
    if path in ("first", "by_hand"):
        at = NOON if path == "by_hand" else None
        return _application(engine, by_hand_at=at, company_facts=facts)
    issues = [{"sentence": None, "reason": flag.removeprefix("judge_answer:")} for flag in flags]
    return _stored(engine, FRESH, "drafted", judge_issues=issues, company_facts=facts)


@pytest.mark.parametrize(
    ("facts", "cited", "before", "warnings"),
    [
        (COMPANY_FACTS, "C2", (UNCITED, WEAKER), []),
        (COMPANY_FACTS, "F1", (WEAKER,), [UNCITED]),
        ([], "F1", (UNCITED,), [WEAKER]),  # nothing found
        (None, "F1", (), [WEAKER]),  # not read, or the read failed
    ],
    ids=["cited", "uncited", "nothing-found", "not-read"],
)
@pytest.mark.parametrize("path", PATHS)
def test_each_path_that_writes_a_letter_is_sent_the_company_facts_and_says_an_opening_without_one(
    data_dir: Path,
    engine: Engine,
    path: str,
    facts: Any,
    cited: str,
    before: tuple[str, ...],
    warnings: list[str],
):
    aid = _to_write(engine, path, facts, before)
    backend = FakeBackend(_answers_of(path, MODEL, cited))

    with client_with(data_dir, backend) as client:
        assert _ask(client, engine, aid, path) in (200, 202)
        assert _warnings(client, aid) == warnings

    spec = backend.specs[0]
    if facts:
        assert json.loads(spec.input)["company_facts"] == SENT_FACTS
        prompt = " ".join(spec.system_prompt.split())
        assert "The cover_letter's first paragraph opens on one of them" in prompt
        assert "only when a fact of the candidate says that subject is a real interest" in prompt
        assert "never invented" in prompt
    else:  # as before the company facts
        assert "company_facts" not in json.loads(spec.input)
        assert "company_facts" not in spec.system_prompt


@pytest.mark.parametrize("path", PATHS)
@pytest.mark.parametrize("facts", [COMPANY_FACTS, None], ids=["not-that-one", "none-stored"])
def test_a_run_citing_a_company_fact_the_application_does_not_have_is_refused_then_retried(
    data_dir: Path, engine: Engine, path: str, facts: Any
):
    aid = _to_write(engine, path, facts)
    before = [] if path in ("first", "by_hand") else [_letter(engine, aid).text]
    refused, again = _answers_of(path, MODEL, "C3")[0], _answers_of(path, MODEL)

    with client_with(data_dir, FakeBackend([refused, *again])) as client:
        url = f"/api/applications/{aid}"
        if path == "variant":  # asked alone: nothing to pick
            asked = client.post(f"{url}/answers/{_letter(engine, aid).id}/variants", json={})
            status = asked.status_code
        else:
            status = _ask(client, engine, aid, path)
        assert status == (202 if path == "first" else 502)  # the first is drafted in background
        with Session(engine) as session:
            assert session.scalars(select(AgentRun.outcome)).all() == ["invalid_citation"]
            assert session.scalars(select(DraftAnswer.text)).all() == before
            error = session.get_one(Application, aid).draft_error or ""
        if path not in ("reject", "short"):  # the candidate waits on those two: the 502 tells them
            assert "cites #C3, which is not a company fact of the application" in error
        assert _ask(client, engine, aid, path) in (200, 202)

    assert MODEL in _letter(engine, aid).text


@pytest.mark.parametrize("with_letter", [True, False], ids=["beside-a-letter", "alone"])
def test_an_answer_that_is_no_cover_letter_may_not_cite_a_company_fact(
    data_dir: Path, engine: Engine, with_letter: bool
):
    why = {"label": "Pourquoi nous ?", "type": "textarea", "required": True}
    fields = [LETTER_FIELD, why] if with_letter else [why]
    aid = _application(engine, company_facts=COMPANY_FACTS)
    with Session(engine) as session, session.begin():
        session.get_one(Application, aid).form_fields = fields
    answer = [{"text": MODEL, "facts": ["F1", "C1"]}]
    output: dict[str, Any] = {"answers": {str(len(fields) - 1): answer}}
    if with_letter:
        output |= {"formal": False, "cover_letter": _body(MODEL, cited="C1")}
    backend = FakeBackend([result(output)])

    with client_with(data_dir, backend) as client:
        assert _ask(client, engine, aid, "first") == 202
        draft = client.get(f"/api/applications/{aid}/draft").json()

    problem = "a sentence outside the cover letter cites #C1, a company fact"
    assert (draft["state"], draft["answers"]) == ("form_captured", [])
    assert draft["draft_error"] == f"Drafting refused: {problem}."
    # A question alone is not even sent them.
    assert ("company_facts" in json.loads(backend.specs[0].input)) is with_letter


def test_the_judge_reads_the_company_facts_text_and_quote_and_what_it_flags_shows(
    data_dir: Path, engine: Engine
):
    aid = _application(engine, company_facts=COMPANY_FACTS)
    verdicts: list[dict[str, Any]] = [{"supported": True, "reason": None}] * 3
    verdicts = [{"supported": False, "reason": "La page dit 40, pas 400."}, *verdicts]
    backend = FakeBackend([_run(MODEL, cited="C1")[0], result({"verdicts": verdicts})])

    with client_with(data_dir, backend) as client:
        _ask(client, engine, aid, "first")
        assert _warnings(client, aid) == ["judge_sentence:1 — La page dit 40, pas 400."]

    judge = backend.specs[1]
    first, second, *_ = json.loads(judge.input)["sentences"]
    assert first["facts"] == [SENT_FACTS[0]]
    assert [(fact["id"], sorted(fact)) for fact in second["facts"]] == [("F1", ["id", "text"])]
    assert "claims about the company" in " ".join(judge.system_prompt.split())


def test_the_judge_of_a_letter_with_no_company_fact_is_asked_as_before(
    data_dir: Path, engine: Engine
):
    backend = FakeBackend(_run(MODEL))
    with client_with(data_dir, backend) as client:
        _ask(client, engine, _application(engine), "first")

    assert "company" not in backend.specs[1].system_prompt


def _cited(shown: dict[str, Any]) -> list[dict[str, Any]]:
    """The facts the first sentence of an answer, or of a variant, cites."""
    return shown["sentences"][0]["facts"]


def test_correct_and_the_variants_show_a_company_fact_with_its_page_and_a_missing_one_as_missing(
    data_dir: Path, engine: Engine
):
    aid = _application(engine, company_facts=COMPANY_FACTS)
    url = f"/api/applications/{aid}"
    backend = FakeBackend([*_run(MODEL, cited="C1"), *_answers_of("variant", MODEL, "C2")])
    c1, c2 = (
        {"id": f"C{n}", "text": fact["text"], "url": fact["url"]}
        for n, fact in enumerate(COMPANY_FACTS, 1)
    )

    with client_with(data_dir, backend) as client:
        _ask(client, engine, aid, "first")
        [letter] = client.get(f"{url}/draft").json()["answers"]
        assert _cited(letter) == [c1]
        assert letter["sentences"][1]["facts"][0]["url"] is None  # the candidate's own fact
        answer = f"{url}/draft/{letter['id']}"
        for asked in (("", {"decision": "accept"}), ("/formal", {"formal": True})):
            assert _cited(client.post(f"{answer}{asked[0]}", json=asked[1]).json()) == [c1]
        variants = client.post(f"{url}/answers/{letter['id']}/variants", json={}).json()
        assert [_cited(variant) for variant in variants] == [[c2]] * 3
        with Session(engine) as session, session.begin():
            session.get_one(Application, aid).company_facts = []
        [letter] = client.get(f"{url}/draft").json()["answers"]
        assert _cited(letter) == [{"id": "C1", "text": None, "url": None}]


@pytest.mark.parametrize("path", ["reject", "short"])
def test_the_letter_a_redraft_returns_shows_its_company_fact(
    data_dir: Path, engine: Engine, path: str
):
    aid = _to_write(engine, path, COMPANY_FACTS)
    url = f"/api/applications/{aid}/draft/{_letter(engine, aid).id}"
    body = {"decision": "reject", "reason": "Trop plat."}

    with client_with(data_dir, FakeBackend(_answers_of(path, MODEL, "C1"))) as client:
        shown = client.post(url if path == "reject" else f"{url}/short", json=body).json()

    [fact] = _cited(shown)
    assert (fact["id"], fact["url"]) == ("C1", COMPANY_FACTS[0]["url"])


def _adjust(client: TestClient, engine: Engine, aid: int, passage: str) -> int:
    """Have one passage of the application's letter written again alone; the status."""
    remark = {"answer_id": _letter(engine, aid).id, "passage": passage, "text": "autre"}
    body = {"remarks": [remark | {"only_passage": True}]}
    return client.post(f"/api/applications/{aid}/rewrite", json=body).status_code


def test_only_the_first_paragraph_of_a_letter_with_a_passage_adjusted_is_its_opening(
    data_dir: Path, engine: Engine
):
    sentences = paragraphed(_body(MODEL, cited="C1"))
    aid = _stored(engine, MODEL, "drafted", sentences=sentences, company_facts=COMPANY_FACTS)
    later = result({"answers": {"0": [{"text": "Je prévois des délais.", "facts": ["C2", "F3"]}]}})
    opening = result({"answers": {"0": [{"text": MODEL, "facts": ["F1"]}]}})
    backend = FakeBackend([later, _judged(), opening, _judged()])

    with client_with(data_dir, backend) as client:
        assert (_adjust(client, engine, aid, F3), _warnings(client, aid)) == (200, [])
        # C2, cited in the second paragraph, is no opening on a company fact.
        assert (_adjust(client, engine, aid, MODEL), _warnings(client, aid)) == (200, [UNCITED])


def test_a_letter_whose_company_fact_is_no_longer_stored_is_adjusted_and_judged_without_it(
    data_dir: Path, engine: Engine
):
    sentences = paragraphed(_body(MODEL, cited="C1"))
    aid = _stored(engine, MODEL, "drafted", sentences=sentences)
    new = result({"answers": {"0": [{"text": "Je prévois des délais.", "facts": ["F3"]}]}})
    backend = FakeBackend([new, _judged()])

    with client_with(data_dir, backend) as client:
        assert (_adjust(client, engine, aid, F3), _warnings(client, aid)) == (200, [WEAKER])

    assert json.loads(backend.specs[1].input)["sentences"][0]["facts"] == []


@pytest.mark.parametrize(
    "ids",
    [
        "(#C1, #F1)",
        "(#F1, C1)",
        "(#C1, C2)",
        "[#F1; C2]",
        "(#C1 C2)",
        "(#C1 C2 C3)",
        "[#F1 C1, C2]",
        "#C1, #C2",
        "#F1, C3",
        "#F1 C3",
        "#C1, #C2, C3",
        "#C1, C2, C3",
    ],
)
def test_a_company_facts_id_written_in_the_letter_is_taken_out(
    data_dir: Path, engine: Engine, ids: str
):
    aid = _application(engine, company_facts=COMPANY_FACTS)
    opening = f"Votre modèle {ids} me plaît, avec mon anglais (#F1) C1."

    with client_with(data_dir, FakeBackend(_run(opening, cited="C1"))) as client:
        _ask(client, engine, aid, "first")

    assert "Votre modèle me plaît, avec mon anglais C1." in _letter(engine, aid).text


@pytest.mark.parametrize(
    ("written", "read"),
    [
        ("anglais #F1, C1 certifié", "anglais, C1 certifié"),
        ("anglais #F1 C1 certifié", "anglais C1 certifié"),
        ("anglais (#F1), C1 certifié", "anglais, C1 certifié"),
        ("anglais (C1) #F1 certifié", "anglais (C1) certifié"),
        ("anglais #C1, C1 certifié", "anglais, C1 certifié"),
        ("anglais #C1,C2 certifié", "anglais,C2 certifié"),
        ("anglais #C3 C1 certifié", "anglais C1 certifié"),
        ("anglais #F1, C1 #F2 certifié", "anglais, C1 certifié"),
        ("anglais #C1; C2 #C2 certifié", "anglais; C2 certifié"),
        ("anglais #F1, C2i certifié", "anglais, C2i certifié"),
        ("anglais #F1, C3.js certifié", "anglais, C3.js certifié"),
    ],
)
def test_a_level_of_english_beside_a_facts_id_stays_in_the_letter(
    data_dir: Path, engine: Engine, written: str, read: str
):
    aid = _application(engine, company_facts=COMPANY_FACTS)
    opening = f"Votre modèle me plaît, avec mon {written}."

    with client_with(data_dir, FakeBackend(_run(opening, cited="C1"))) as client:
        _ask(client, engine, aid, "first")

    assert f"Votre modèle me plaît, avec mon {read}." in _letter(engine, aid).text


@pytest.mark.parametrize(
    ("facts", "warning"), [(COMPANY_FACTS, UNCITED), ([], WEAKER)], ids=["uncited", "weaker"]
)
def test_an_opening_without_a_company_fact_never_blocks_the_answers_gate(
    data_dir: Path, engine: Engine, facts: Any, warning: str
):
    aid = _application(engine, company_facts=facts)

    with client_with(data_dir, FakeBackend(_run(MODEL))) as client:
        _ask(client, engine, aid, "first")
        url = f"/api/applications/{aid}"
        client.post(f"{url}/draft/{_letter(engine, aid).id}", json={"decision": "accept"})
        assert _warnings(client, aid) == [warning]
        assert client.post(f"{url}/answers-checked").status_code == 204

    assert application_of(engine, aid).state == "answers_checked"


@pytest.mark.parametrize(
    ("facts", "supported", "state", "stopped"),
    [
        ([], True, "answers_checked", None),
        ([], False, "drafted", "judge_warning"),  # another warning beside it
        (COMPANY_FACTS, True, "drafted", "judge_warning"),
    ],
    ids=["from-the-offer-alone", "and-a-sentence", "uncited"],
)
def test_fast_apply_passes_the_answers_gate_on_an_opening_from_the_offer_alone(
    data_dir: Path, engine: Engine, facts: Any, supported: bool, state: str, stopped: str | None
):
    aid = fast_applying(engine, "form_captured", form_fields=[LETTER_FIELD], company_facts=facts)
    verdicts = [{"supported": supported, "reason": None}] * 4
    backend = FakeBackend([_run(MODEL)[0], result({"verdicts": verdicts})])

    draft_application(AgentRunner(backend), engine, aid, load_profile(data_dir), data_dir)

    application = application_of(engine, aid)
    assert (application.state, application.fast_apply_stopped) == (state, stopped)
    assert application.send_authorized_at is None
