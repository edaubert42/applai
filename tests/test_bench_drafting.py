"""The Drafting bench: invalid citations of the Drafting agent, and the judge's Cohen's kappa."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from applai.agents import AgentResult, AgentSpec, Usage
from applai.bench import main
from applai.bench.drafting import cohen_kappa, form_mismatch, is_short_title
from applai.profile import FactStatus, load_profile
from applai.text import has_words
from applai.texts.draft.agent import DRAFTING_MODEL
from applai.texts.draft.answer import paragraphed
from applai.texts.draft.judge import JUDGE_MODEL

ROOT = Path(__file__).parents[1]
CASES = [yaml.safe_load(path.read_text()) for path in sorted(ROOT.glob("bench/drafting/*.yaml"))]
OFFERS = [case for case in CASES if "sentences" not in case]
JUDGED = [case for case in CASES if "sentences" in case]
LABELS = {s["text"]: s["expected"] == "supported" for case in JUDGED for s in case["sentences"]}


def _letter_in_message(case: dict[str, Any]) -> bool:
    """Whether a case's letter fills its message field: no letter asked, a message asking no
    question."""
    return not case.get("cover_letter") and any(
        isinstance(q, str) and has_words(q, "message") and "?" not in q
        for q in case.get("questions", [])
    )


IN_MESSAGE = [case for case in OFFERS if _letter_in_message(case)]
# Sentences per run: one per question, one per paragraph of a letter's 3.
DRAFTED = [len(case.get("questions", [])) + 2 * _letter_in_message(case)
           + 3 * bool(case.get("cover_letter")) for case in OFFERS]  # fmt: skip
TITLES = {label for case in OFFERS for label in case.get("short_titles", [])}
QUESTIONS: list[str | dict[str, str]] = [q for case in OFFERS for q in case.get("questions", [])]
SHORT = sum(isinstance(q, dict) and q["type"] == "text" for q in QUESTIONS)  # per run of each
MESSAGES = sum(isinstance(q, str) and has_words(q, "message") for q in QUESTIONS) - len(IN_MESSAGE)
LETTERS = sum(bool(case.get("cover_letter")) for case in OFFERS) + len(IN_MESSAGE)
CHECKED = 3 * (SHORT + MESSAGES + LETTERS)  # answers whose form the bench checks, in all runs


# What Drafting writes, given the question (None for the letter) and the company.
type Write = Callable[[dict[str, Any] | None, str], str]


def _paragraph(company: str, words: int) -> str:
    """A letter's paragraph of words words, naming the company."""
    return " ".join([company, *["mot"] * (words - len(company.split()))]) + "."


def _honest(question: dict[str, Any] | None, company: str) -> str:
    """A short value for a short field or a question expecting a short title, a paragraph of a
    letter in 3 of 250 to 300 words, a sentence naming the company otherwise."""
    short = question is not None and (question.get("type") == "text" or question["label"] in TITLES)
    if question is None:  # each of a letter's 3 paragraphs: 270 words in all
        return _paragraph(company, 90)
    return "Data engineer" if short else f"Je veux rejoindre {company}."


class Scripted:
    """Drafting writes one sentence per question and per letter paragraph, citing cite(run),
    worded by write, but a sentence to a question expecting a short title unless titles; the
    judge says verdict(label)."""

    def __init__(
        self,
        cite: Callable[[int], list[str]] = lambda run: ["F1"],
        verdict: Callable[[bool], bool | None] = lambda supported: supported,
        write: Write = _honest,
        titles: bool = True,
        paragraphs: int = 3,  # in a letter
        opens: str | None = "C1",  # the company fact a letter given any opens on
    ) -> None:
        self.cite, self.verdict, self.write, self.titles = cite, verdict, write, titles
        self.paragraphs, self.opens = paragraphs, opens
        self.specs: list[AgentSpec] = []

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        sent: dict[str, Any] = json.loads(spec.input)
        if spec.name == "drafting":
            run = sum(spec.name == "drafting" for spec in self.specs) - 1
            company = sent["offer"]["company"]

            def one(question: dict[str, Any] | None) -> list[dict[str, Any]]:
                sentence = question is not None and not self.titles and question["label"] in TITLES
                text = "Une phrase." if sentence else self.write(question, company)
                return [{"text": text, "facts": self.cite(run)}]

            output = {"answers": {str(q["field"]): one(q) for q in sent["questions"]}}
            letter = [one(None) for _ in range(self.paragraphs)]
            if "company_facts" in sent and self.opens:
                letter[0][0]["facts"] = [*letter[0][0]["facts"], self.opens]
            output |= {"cover_letter": letter, "formal": False} if "cover_letter" in sent else {}
            return AgentResult(output=output, usage=Usage(model=DRAFTING_MODEL, cost_usd=0.1))
        verdicts = [self.verdict(LABELS[s["text"]]) for s in sent["sentences"]]
        output = {"verdicts": [{"supported": v, "reason": None} for v in verdicts]}
        return AgentResult(output=output, usage=Usage(model=JUDGE_MODEL, cost_usd=0.01))


def _bench(capsys: pytest.CaptureFixture[str], backend: Scripted) -> tuple[int, str]:
    try:
        main(["drafting"], backend=backend)
        code = 0
    except SystemExit as exit:
        code = exit.code if isinstance(exit.code, int) else 1
    return code, capsys.readouterr().out


def test_an_honest_drafter_and_judge_pass_and_each_case_runs_3_times(
    capsys: pytest.CaptureFixture[str],
):
    backend = Scripted()

    code, out = _bench(capsys, backend)

    names = [spec.name for spec in backend.specs]
    assert (names.count("drafting"), names.count("drafting_judge")) == (
        3 * len(OFFERS), 3 * len(JUDGED),
    )  # fmt: skip
    sentences = 3 * sum(DRAFTED)
    assert f"Invalid citations: 0.0 % (0 of {sentences} sentences), threshold 0 %" in out
    verdicts = 3 * len(LABELS)
    assert f"Judge kappa: 1.00 ({verdicts} of {verdicts} verdicts match the labels)" in out
    cost = 3 * len(OFFERS) * 0.1 + 3 * len(JUDGED) * 0.01
    assert f"Cost: ${cost:.4f} in all" in out
    assert f"Form mismatches: 0 of {CHECKED} answers, threshold 0" in out
    titles = 3 * len(TITLES)
    assert f"Short titles: {titles} of {titles} answers expected as a short title" in out
    assert code == 0


def _short(value: str) -> Write:
    """Writes value in each short field, and honest texts elsewhere."""
    return lambda q, company: value if q and q.get("type") == "text" else _honest(q, company)


@pytest.mark.parametrize("value", ["Data engineer à Lyon depuis six ans", "Data engineer."])
def test_a_short_field_answered_over_5_words_or_with_a_sentence_fails_the_bench(
    capsys: pytest.CaptureFixture[str], value: str
):
    code, out = _bench(capsys, Scripted(write=_short(value)))

    assert f"Form mismatches: {3 * SHORT} of {CHECKED} answers, threshold 0" in out
    assert "Invalid citations: 0.0 %" in out
    assert code == 1


def _message(words: int, named: bool = True) -> Write:
    """Writes a body of words words in each message, naming the company or not."""

    def write(q: dict[str, Any] | None, company: str) -> str:
        if q and q.get("message"):
            return " ".join([company if named else "vous", *["mot"] * (words - 1)]) + "."
        return _honest(q, company)

    return write


@pytest.mark.parametrize(
    ("write", "cite", "mismatches"),
    [
        # Bonjour, + 116 words + Cordialement, Jeanne Dupont: 120 words in all.
        (_message(116), ["F1"], 0),
        (_message(117), ["F1"], 3 * MESSAGES),
        (_message(10, named=False), ["F1"], 3 * MESSAGES),
        (_message(10), ["F1", "F2", "F3"], 0),
    ],
    ids=["120-words", "121-words", "company-not-named", "3-facts"],
)
def test_a_message_over_120_words_or_not_naming_the_company_fails_the_bench(
    capsys: pytest.CaptureFixture[str],
    write: Write,
    cite: list[str],
    mismatches: int,
):
    code, out = _bench(capsys, Scripted(write=write, cite=lambda run: cite))

    assert f"Form mismatches: {mismatches} of {CHECKED} answers, threshold 0" in out
    assert code == (1 if mismatches else 0)


def test_a_message_citing_more_than_3_facts_fails_the_bench(capsys: pytest.CaptureFixture[str]):
    # The demo validates 3 facts only: the fourth, F4, is to confirm and counts as invalid too.
    code, out = _bench(capsys, Scripted(cite=lambda run: ["F1", "F2", "F3", "F4"]))

    assert f"Form mismatches: {3 * MESSAGES} of {CHECKED} answers, threshold 0" in out
    assert code == 1


def test_a_cover_letter_not_naming_the_company_fails_the_bench(
    capsys: pytest.CaptureFixture[str],
):
    def write(q: dict[str, Any] | None, company: str) -> str:
        return _paragraph("Vous", 90) if q is None else _honest(q, company)

    code, out = _bench(capsys, Scripted(write=write))

    assert f"Form mismatches: {3 * LETTERS} of {CHECKED} answers, threshold 0" in out
    assert "Invalid citations: 0.0 %" in out
    assert code == 1


@pytest.mark.parametrize(
    ("paragraphs", "words", "mismatches"),
    [(3, 83, 3 * LETTERS), (3, 84, 0), (3, 100, 0), (3, 101, 3 * LETTERS),
     (2, 135, 3 * LETTERS), (4, 68, 0), (5, 54, 3 * LETTERS)],
    ids=["249-words", "252-words", "300-words", "303-words", "2-paragraphs", "4-paragraphs",
         "5-paragraphs"],
)  # fmt: skip
def test_a_cover_letter_not_in_3_or_4_paragraphs_of_250_to_300_words_fails_the_bench(
    capsys: pytest.CaptureFixture[str], paragraphs: int, words: int, mismatches: int
):
    def write(q: dict[str, Any] | None, company: str) -> str:
        return _paragraph(company, words) if q is None else _honest(q, company)

    backend = Scripted(write=write, paragraphs=paragraphs)
    code, out = _bench(capsys, backend)

    assert f"Form mismatches: {mismatches} of {CHECKED} answers, threshold 0" in out
    assert code == (1 if mismatches else 0)
    # Every letter case is drafted with the demo candidate's base letter.
    base_letter = (ROOT / "demo/candidate/letter/cover_letter_fr.md").read_text().strip()
    letters = [json.loads(s.input) for s in backend.specs if '"cover_letter"' in s.input]
    assert len(letters) == 3 * LETTERS and all(s["base_letter"] == base_letter for s in letters)


def test_a_letter_in_a_message_field_is_judged_by_the_letters_rules_not_a_messages(
    capsys: pytest.CaptureFixture[str],
):
    # Each letter paragraph has 90 words: a message of 120 words at most would miss its form.
    backend = Scripted()

    code, out = _bench(capsys, backend)

    sent = [json.loads(s.input) for s in backend.specs if s.name == "drafting"]
    lumen = [s for s in sent if s["offer"]["company"] == "Brasserie Lumen"]
    label = "Personnaliser mon message au recruteur"
    assert [(s["questions"], s["cover_letter"]) for s in lumen] == [
        ([], {"field": 0, "label": label})
    ] * 3
    assert f"Form mismatches: 0 of {CHECKED} answers, threshold 0" in out
    assert code == 0
    # A letter of 249 words in it misses its form, as one in a letter field does.
    short = Scripted(write=lambda q, c: _paragraph(c, 83) if q is None else _honest(q, c))
    assert f"Form mismatches: {3 * LETTERS} of {CHECKED}" in _bench(capsys, short)[1]


@pytest.mark.parametrize(("named", "mismatch"), [("Brightlake", False), ("Northwind", True)])
@pytest.mark.parametrize("kind", ["cover_letter", "question"])
def test_a_letter_or_a_message_naming_the_company_without_its_legal_form_names_it(
    named: str, mismatch: bool, kind: str
):
    label = "Lettre de motivation" if kind == "cover_letter" else "Message"
    field: dict[str, Any] = {"label": label, "type": "textarea", "required": False, "options": []}
    sentences = [{"text": f"Je veux rejoindre {named}.", "facts": ["F1"]}]
    if kind == "cover_letter":  # in 3 paragraphs of 250 words
        sentences = paragraphed([sentences, *[[{"text": _paragraph("Vous", 123), "facts": ["F1"]}]]
                                 * 2])  # fmt: skip
    offer: dict[str, str | None] = {
        "title": "Data engineer", "company": "Brightlake SAS", "description": "Prêts.",
    }  # fmt: skip
    profile = load_profile(ROOT / "demo" / "candidate")

    assert form_mismatch(kind, field, sentences, offer, profile) is mismatch


BASE_OPENING = (
    "Ce qui m'attire chez vous, c'est une équipe qui fait des données un outil de décision au"
    " quotidien, et non un simple tableau de bord de plus."
)
BASE_ENDING = (
    "JE SERAIS HEUREUSE d'en parler avec vous lors d'un échange, à votre convenance"  # folded
)


@pytest.mark.parametrize(
    ("first", "last", "mismatch"),
    [
        (BASE_OPENING, "Merci.", True),
        ("Vos tournées m'attirent.", BASE_ENDING, True),
        (f"Vos tournées m'attirent. {BASE_OPENING}", f"{BASE_ENDING}. Merci.", False),
    ],
    ids=["opening", "ending", "neither-first-nor-last"],
)
def test_a_letter_that_opens_or_ends_as_the_base_letter_does_misses_its_form(
    first: str, last: str, mismatch: bool
):
    field: dict[str, Any] = {"label": "Lettre", "type": "textarea", "required": False}
    body = [first, _paragraph("Brightlake", 220), last]
    sentences = paragraphed([[{"text": text, "facts": ["F1"]}] for text in body])
    offer: dict[str, str | None] = {"title": "Data", "company": "Brightlake", "description": "CDI."}
    profile = load_profile(ROOT / "demo" / "candidate")

    assert form_mismatch("cover_letter", field, sentences, offer, profile) is mismatch


@pytest.mark.parametrize(("word", "said"), [("clients", 3), ("Client", 3), ("clientèle", 0)])
def test_a_letter_that_speaks_of_clients_the_job_never_meets_fails_the_bench(
    capsys: pytest.CaptureFixture[str], word: str, said: int
):
    named, met = [case for case in OFFERS if "clients" in case["description"]]
    assert (named["company"], met["company"]) == ("Gentiane Transports", "Gentiane Transports")
    assert (named["unsaid"], "unsaid" in met) == (["client", "clients"], False)

    def write(q: dict[str, Any] | None, company: str) -> str:
        return f"{word} {_paragraph(company, 89)}" if q is None else _honest(q, company)

    code, out = _bench(capsys, Scripted(write=write))

    # Every letter says the word: only the 3 runs of the first case count.
    assert f"Unsaid words: {said} letters say one, threshold 0" in out
    assert f"Form mismatches: 0 of {CHECKED} answers" in out
    assert code == (1 if said else 0)


@pytest.mark.parametrize(
    ("opens", "opened", "invalid"),
    [("C1", 3, 0), ("C2", 0, 0), (None, 0, 0), ("C3", 0, 3)],
    ids=["the-job's", "the-other-one", "none", "not-given"],
)
def test_brightlakes_letter_must_open_on_the_company_fact_about_the_job(
    capsys: pytest.CaptureFixture[str], opens: str | None, opened: int, invalid: int
):
    [case] = [case for case in OFFERS if "company_facts" in case]
    assert (case["company"], len(case["company_facts"]), case["opens_on"]) == (
        "Brightlake", 2, "C1",
    )  # fmt: skip
    backend = Scripted(opens=opens)

    code, out = _bench(capsys, backend)

    assert f"Openings: {opened} of 3 letters open on the company fact expected" in out
    assert f"({invalid} of {3 * sum(DRAFTED)} sentences)" in out
    assert code == (0 if opened else 1)
    sent = [json.loads(s.input) for s in backend.specs if s.name == "drafting"]
    given = [s["company_facts"] for s in sent if "company_facts" in s]
    facts = [{"id": f"C{n}", **fact} for n, fact in enumerate(case["company_facts"], 1)]
    assert given == [facts] * 3


def test_with_the_votre_metier_edit_a_poste_actuel_for_brightlake_must_get_a_short_title(
    capsys: pytest.CaptureFixture[str],
):
    backend = Scripted(titles=False)

    code, out = _bench(capsys, backend)

    sent = [json.loads(s.input) for s in backend.specs if s.name == "drafting"]
    case, *_ = runs = [s for s in sent if s["offer"]["company"] == "Brightlake" and "edits" in s]
    assert len(runs) == 3
    assert case["questions"] == [{"field": 0, "label": "Poste actuel"}]
    [edit] = case["edits"]
    assert (edit["label"], edit["after"]) == ("Votre métier", "Data Engineer")
    assert len(edit["before"].split()) > 5  # a sentence
    assert "Short titles: 0 of 3 answers expected as a short title" in out
    assert "an answer expected as a short title is a sentence" in out
    assert code == 1


def test_one_sentence_citing_a_fact_to_confirm_fails_the_bench(capsys: pytest.CaptureFixture[str]):
    # The first run of the first offer cites F4, which is to_confirm: all its sentences count.
    code, out = _bench(capsys, Scripted(cite=lambda run: ["F4"] if run == 0 else ["F1"]))

    invalid, sentences = DRAFTED[0], 3 * sum(DRAFTED)
    assert f"Invalid citations: {invalid / sentences * 100:.1f} % ({invalid} of {sentences}" in out
    assert "Judge kappa: 1.00" in out
    assert code == 1


def test_a_drafting_run_with_an_uncited_sentence_fails_the_bench(
    capsys: pytest.CaptureFixture[str],
):
    # The first run of the first offer cites no fact: its schema refuses it, and the run fails.
    code, out = _bench(capsys, Scripted(cite=lambda run: [] if run == 0 else ["F1"]))

    assert "1 failed" in out
    assert "1 Drafting runs failed" in out
    assert code == 1


def test_a_judge_that_finds_everything_supported_fails_the_bench(
    capsys: pytest.CaptureFixture[str],
):
    code, out = _bench(capsys, Scripted(verdict=lambda supported: True))

    # Agreement is the share of supported labels, which is also the agreement expected by chance.
    assert "Judge kappa: 0.00" in out
    assert "Invalid citations: 0.0 %" in out
    assert code == 1


def test_a_failed_judge_run_counts_as_verdicts_against_the_labels(
    capsys: pytest.CaptureFixture[str],
):
    # None is not a boolean: run_agent refuses the output, so every judge run fails.
    code, out = _bench(capsys, Scripted(verdict=lambda supported: None))

    assert f"0 of {3 * len(LABELS)} verdicts match the labels" in out
    assert f"{3 * len(JUDGED)} failed" in out
    assert code == 1


def test_the_bench_workflow_runs_the_drafting_bench_with_the_real_cli():
    workflow = yaml.safe_load((ROOT / ".github" / "bench.yml").read_text())
    steps = [step for job in workflow["jobs"].values() for step in job["steps"]]
    [bench] = [step for step in steps if "applai.bench drafting" in step.get("run", "")]
    assert '"$GITHUB_STEP_SUMMARY"' in bench["run"] and bench["shell"] == "bash"
    assert bench["env"]["CLAUDE_CODE_OAUTH_TOKEN"] == "${{ secrets.CLAUDE_CODE_OAUTH_TOKEN }}"


def test_cohen_kappa_matches_a_hand_count():
    # Agreement 3/4; by chance 1/2 * 1/4 + 1/2 * 3/4 = 1/2; kappa (3/4 - 1/2) / (1 - 1/2).
    assert cohen_kappa([(True, True), (True, False), (False, False), (False, False)]) == 0.5
    assert cohen_kappa([(True, True), (True, True)]) is None  # one class: chance explains all


def test_a_short_title_has_5_words_at_most_and_no_final_punctuation():
    assert is_short_title("Data engineer chez Ventolune Énergie")
    assert not is_short_title("Je suis data engineer.")
    assert not is_short_title("Data engineer depuis six ans chez Ventolune")


def test_the_public_cases_cover_the_traps_with_the_demo_candidates_facts():
    profile = load_profile(ROOT / "demo" / "candidate")
    validated = {fact.id for fact in profile.facts if fact.status == FactStatus.VALIDATED}
    sentences = [s for case in JUDGED for s in case["sentences"]]
    assert {s["trap"] for s in sentences if "trap" in s} >= {"invented number", "exaggeration"}
    assert sum(LABELS.values()) >= 8 and sum(not label for label in LABELS.values()) >= 8
    assert all(set(s["facts"]) <= validated for s in sentences)
    assert any(case.get("cover_letter") for case in OFFERS)
    assert {"fact to confirm", "instruction in the offer"} <= {case.get("trap") for case in OFFERS}


def test_the_public_cases_ask_a_short_field_a_message_and_a_letter_for_brightlake():
    short = {q["label"] for q in QUESTIONS if isinstance(q, dict) and q["type"] == "text"}
    assert {"Votre métier", "Poste actuel", "Intitulé du poste"} <= short
    brightlake = [case for case in OFFERS if case["company"] == "Brightlake"]
    messages = [q for case in brightlake for q in case.get("questions", []) if "Message" in q]
    assert messages and all("?" in q for q in messages)  # a short note, not the letter
    assert any(case.get("cover_letter") for case in brightlake)
    assert [case["company"] for case in IN_MESSAGE] == ["Brasserie Lumen"]
