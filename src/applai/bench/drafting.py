"""The Drafting bench: citations and forms of the Drafting agent, and the judge against labels.

bench/drafting/ holds two kinds of case, for the demo candidate. An offer case (an offer, its
open questions, maybe a cover letter) is drafted RUNS times; a sentence is invalid when code
refuses its citation (applai.texts.draft.checks.citation_problem), and an answer misses its form
when a short field gets more than a short value (is_short_title), a message is too long, cites
too many facts or does not name the company, or a letter does not name it, is not in 3 or
4 paragraphs of 250 to 300 words, or opens or ends as the base letter does (form_mismatch): the
bench fails when any is. A letter is drafted with the demo candidate's base letter, as Drafting
receives it. An offer case may give the candidate's past edits, as Drafting receives them,
questions whose answer must then be a short title, words its letter must leave unsaid, and
company facts with the one its letter's first paragraph must cite: the bench fails when one is
not. A judge case lists sentences citing facts, each
labeled supported or unsupported by a human; the judge reads each case RUNS times, as it reads
one application, and the bench fails when Cohen's kappa between its verdicts and the labels is
under KAPPA_THRESHOLD. A failed Drafting run (its schema refuses an uncited sentence) fails the
bench; a failed judge run counts as verdicts against every label of its case.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from applai.agents import AgentError, AgentRunner, Backend
from applai.bench.triage import DEMO_DIR, BenchError
from applai.profile import Profile, load_profile
from applai.text import fold, has_words, names_company
from applai.texts.draft.agent import DRAFTING_MODEL, drafting_spec
from applai.texts.draft.answer import (
    COVER_LETTER,
    QUESTION,
    answer_text,
    letter_problem,
    paragraphed,
    rendered,
)
from applai.texts.draft.checks import citation_problem
from applai.texts.draft.fields import drafted_fields, is_message
from applai.texts.draft.judge import JUDGE_MODEL, judge_spec
from applai.texts.draft.opening import letter_sentences

RUNS = 3
KAPPA_THRESHOLD = 0.6
SHORT_WORDS = 5  # at most, in a short field's value or a short title
MESSAGE_WORDS, MESSAGE_FACTS = 120, 3  # at most, in a message with its greeting and closing
PUBLIC_CASES = Path(__file__).resolve().parents[3] / "bench" / "drafting"
_LETTER_LABEL = "Lettre de motivation"

_Text = Annotated[str, Field(min_length=1)]


class _Case(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ShortQuestion(_Case):
    label: _Text
    type: Literal["text"]


class Edit(_Case):
    """One of the candidate's past edits, as applai.texts.draft.agent.prompt_edits gives it."""

    label: _Text
    before: _Text
    after: _Text


class CompanyFact(_Case):
    """One company fact, as applai.texts.draft.company.prompt_company_facts gives it, its id
    being C and its place in the case's list."""

    text: _Text
    quote: _Text


class OfferCase(_Case):
    title: _Text
    company: _Text
    description: _Text
    questions: list[_Text | ShortQuestion] = []  # a label alone is a textarea's
    cover_letter: bool = False
    edits: list[Edit] = []
    short_titles: list[_Text] = []  # questions whose answer must be a short title
    unsaid: list[_Text] = []  # words its cover letter must not say
    company_facts: list[CompanyFact] = []
    opens_on: _Text | None = None  # the company fact its cover letter's first paragraph must cite
    trap: _Text | None = None

    @property
    def sent_facts(self) -> list[dict[str, str]]:
        """Its company facts as Drafting's input receives them."""
        return [{"id": f"C{n}", **f.model_dump()} for n, f in enumerate(self.company_facts, 1)]

    @property
    def labels(self) -> list[str]:
        """Each question's label, in the case's order."""
        return [q if isinstance(q, str) else q.label for q in self.questions]

    @model_validator(mode="after")
    def _drafts_something(self) -> "OfferCase":
        if not self.questions and not self.cover_letter:
            raise ValueError("an offer case needs questions or a cover letter")
        if not set(self.short_titles) <= set(self.labels):
            raise ValueError("a short title is expected only for a question of the case")
        if (self.unsaid or self.company_facts) and not self.cover_letter:
            raise ValueError("words are unsaid, and company facts cited, only in a cover letter")
        if self.opens_on is not None and self.opens_on not in {f["id"] for f in self.sent_facts}:
            raise ValueError("a letter opens only on a company fact of the case")
        return self


class LabeledSentence(_Case):
    text: _Text
    facts: Annotated[list[Annotated[str, Field(pattern=r"^F[1-9][0-9]*$")]], Field(min_length=1)]
    expected: Literal["supported", "unsupported"]
    trap: _Text | None = None


class JudgeCase(_Case):
    sentences: Annotated[list[LabeledSentence], Field(min_length=1)]


_CASE = TypeAdapter[OfferCase | JudgeCase](OfferCase | JudgeCase)


def load_cases(directory: Path, profile: Profile) -> list[tuple[str, OfferCase | JudgeCase]]:
    """The cases of a directory, with their names, in file-name order."""
    paths = sorted(directory.glob("*.yaml"))
    if not paths:
        raise BenchError(f"no bench case in {directory}")
    known = {fact.id for fact in profile.facts}
    cases: list[tuple[str, OfferCase | JudgeCase]] = []
    for path in paths:
        try:
            case = _CASE.validate_python(yaml.safe_load(path.read_bytes()))
        except (OSError, yaml.YAMLError, ValidationError):
            case = None
        if case is None:
            raise BenchError(f"{path.name}: refused")
        if isinstance(case, JudgeCase) and any(set(s.facts) - known for s in case.sentences):
            raise BenchError(f"{path.name}: cites a fact that is not in the profile")
        cases.append((path.stem, case))
    return cases


def cohen_kappa(pairs: list[tuple[bool, bool]]) -> float | None:
    """Cohen's kappa of (label, verdict) pairs; None when chance explains every agreement."""
    if not pairs:
        return None
    agreed = sum(label == verdict for label, verdict in pairs) / len(pairs)
    labels = sum(label for label, _ in pairs) / len(pairs)
    verdicts = sum(verdict for _, verdict in pairs) / len(pairs)
    chance = labels * verdicts + (1 - labels) * (1 - verdicts)
    return None if chance == 1 else (agreed - chance) / (1 - chance)


@dataclass
class _Totals:
    sentences: int = 0
    invalid: int = 0
    checked: int = 0  # answers whose form is checked (form_mismatch)
    mismatched: int = 0
    pairs: list[tuple[bool, bool]] = field(default_factory=list[tuple[bool, bool]])
    drafting_runs: int = 0
    judge_runs: int = 0
    failed: int = 0
    drafting_failed: int = 0
    drafting_cost: float = 0.0
    judge_cost: float = 0.0
    titles: int = 0  # answers expected as a short title
    short: int = 0  # of those, the ones that are
    said: int = 0  # letters that say a word their case wants unsaid
    openings: int = 0  # letters expected to open on a company fact
    opened: int = 0  # of those, the ones that do

    @property
    def invalid_rate(self) -> float | None:
        return self.invalid / self.sentences if self.sentences else None

    @property
    def kappa(self) -> float | None:
        return cohen_kappa(self.pairs)


def run_drafting_bench(backend: Backend) -> bool:
    """Run the public bench, print its report and say whether it passed."""
    profile = load_profile(DEMO_DIR)
    runner = AgentRunner(backend)
    totals = _Totals()
    lines = ["## Drafting bench", "", "| Case | Sentences drafted | Invalid citations"
             " | Verdicts matching the labels |", "|---|---:|---:|---:|"]  # fmt: skip
    for name, case in load_cases(PUBLIC_CASES, profile):
        sentences, invalid, pairs = totals.sentences, totals.invalid, len(totals.pairs)
        for _ in range(RUNS):
            if isinstance(case, OfferCase):
                _draft(runner, case, profile, totals)
            else:
                _judge(runner, case, profile, totals)
        if isinstance(case, OfferCase):
            row = f"{totals.sentences - sentences} | {totals.invalid - invalid} | "
        else:
            matching = sum(label == verdict for label, verdict in totals.pairs[pairs:])
            row = f" |  | {matching} of {len(totals.pairs) - pairs}"
        lines.append(f"| {name} | {row} |")
    print("\n".join([*lines, "", *_summary(totals)]))
    return _failures(totals) == []


def is_short_title(text: str) -> bool:
    """A title or a short value, not a sentence: SHORT_WORDS words at most, with no final
    sentence mark."""
    return len(text.split()) <= SHORT_WORDS and not text.rstrip().endswith((".", "!", "?"))


def case_fields(case: OfferCase) -> list[dict[str, Any]]:
    """An offer case's form: each question as a textarea or a short field, then the cover
    letter's textarea if asked."""
    asked = [*case.questions, *([_LETTER_LABEL] if case.cover_letter else [])]
    return [{"label": q, "type": "textarea", "required": False, "options": []} if isinstance(q, str)
            else {"label": q.label, "type": q.type, "required": False, "options": []}
            for q in asked]  # fmt: skip


def form_mismatch(
    kind: str,
    field: dict[str, Any],
    sentences: list[dict[str, Any]],
    offer: dict[str, str | None],
    profile: Profile,
) -> bool | None:
    """Whether a drafted answer misses the form its field asks for; None when none is checked.

    A short value is as short as a title (is_short_title); a message, with its greeting and
    closing line, has at most MESSAGE_WORDS words citing at most MESSAGE_FACTS facts, and names
    the company; so does a letter, whose body has the structure Drafting checks (letter_problem)
    and neither opens nor ends with the base letter's sentence.
    """
    text, company = answer_text(kind, field, sentences, offer, profile), offer["company"] or ""
    if kind == COVER_LETTER:
        formed = letter_problem(sentences) is None and names_company(text, company)
        return not formed or _keeps_base_ends(rendered(sentences), profile)
    if field["type"] == "text":
        return not is_short_title(text)
    if is_message(field):
        facts = {fact for sentence in sentences for fact in sentence["facts"]}
        return (len(text.split()) > MESSAGE_WORDS or len(facts) > MESSAGE_FACTS
                or not names_company(text, company))  # fmt: skip
    return None


def _keeps_base_ends(body: str, profile: Profile) -> bool:
    """Whether a letter's first or last sentence is a base letter's, folded."""
    bases = filter(None, (profile.base_letters.fr, profile.base_letters.en))
    ends = [(fold(s[0]), fold(s[-1])) for s in map(letter_sentences, (body, *bases)) if s]
    return any(ends[0][0] == first or ends[0][1] == last for first, last in ends[1:])


def _draft(runner: AgentRunner, case: OfferCase, profile: Profile, totals: _Totals) -> None:
    fields = case_fields(case)
    questions, letter = drafted_fields(fields)
    offer: dict[str, str | None] = {
        "title": case.title, "company": case.company, "description": case.description,
    }  # fmt: skip
    edits = [edit.model_dump() for edit in case.edits]
    totals.drafting_runs += 1
    totals.titles += len(case.short_titles)
    totals.openings += case.opens_on is not None
    try:
        result = runner.run_agent(
            drafting_spec(
                offer,
                fields,
                questions,
                letter,
                profile,
                edits=edits,
                company_facts=case.sent_facts,
            )
        )
    except AgentError:
        totals.failed += 1
        totals.drafting_failed += 1
        return
    totals.drafting_cost += result.usage.cost_usd
    answers: dict[str, Any] = result.output["answers"]
    for label in case.short_titles:  # a missing answer is no title
        answer: list[dict[str, Any]] | dict[str, str] = answers[str(case.labels.index(label))]
        totals.short += isinstance(answer, list) and is_short_title(rendered(answer))
    drafted: list[tuple[str, dict[str, Any], list[dict[str, Any]]]] = [
        (QUESTION, fields[i], answers[str(i)])  # a missing answer has no sentence to measure
        for i in questions if isinstance(answers[str(i)], list)
    ]  # fmt: skip
    if letter is not None:  # every paragraph's sentences
        body = paragraphed(result.output["cover_letter"])
        drafted.append((COVER_LETTER, fields[letter], body))
        totals.said += any(has_words(rendered(body), word) for word in case.unsaid)
        totals.opened += any(case.opens_on in s["facts"] for s in body if s["paragraph"] == 0)
    known = [fact["id"] for fact in case.sent_facts]
    for kind, _, answer in drafted:
        citable = known if kind == COVER_LETTER else None
        totals.sentences += len(answer)
        totals.invalid += sum(citation_problem([s], profile, citable) is not None for s in answer)
    checked = [form_mismatch(kind, f, answer, offer, profile) for kind, f, answer in drafted]
    totals.checked += sum(mismatch is not None for mismatch in checked)
    totals.mismatched += sum(mismatch is True for mismatch in checked)


def _judge(runner: AgentRunner, case: JudgeCase, profile: Profile, totals: _Totals) -> None:
    labels = [s.expected == "supported" for s in case.sentences]
    totals.judge_runs += 1
    try:
        result = runner.run_agent(judge_spec([s.model_dump() for s in case.sentences], profile))
    except AgentError:
        totals.failed += 1
        totals.pairs += [(label, not label) for label in labels]
        return
    totals.judge_cost += result.usage.cost_usd
    verdicts = [bool(verdict["supported"]) for verdict in result.output["verdicts"]]
    totals.pairs += list(zip(labels, verdicts, strict=True))


def _failures(totals: _Totals) -> list[str]:
    failures: list[str] = []
    if totals.invalid_rate is None or totals.invalid_rate > 0:
        failures.append("a sentence cites a fact it may not, or none was drafted")
    if totals.mismatched:
        failures.append(f"{totals.mismatched} answers miss the form their field asks for")
    if totals.drafting_failed:
        failures.append(f"{totals.drafting_failed} Drafting runs failed (uncited sentence, say)")
    if totals.kappa is None or totals.kappa < KAPPA_THRESHOLD:
        failures.append(f"the judge's kappa is under {KAPPA_THRESHOLD}")
    if totals.short < totals.titles:
        failures.append("an answer expected as a short title is a sentence")
    if totals.said:
        failures.append(f"{totals.said} letters say a word their case wants unsaid")
    if totals.opened < totals.openings:
        failures.append("a letter does not open on the company fact its case expects")
    return failures


def _summary(totals: _Totals) -> list[str]:
    rate = "n/a" if totals.invalid_rate is None else f"{totals.invalid_rate * 100:.1f} %"
    kappa = "n/a" if totals.kappa is None else f"{totals.kappa:.2f}"
    matching = sum(label == verdict for label, verdict in totals.pairs)
    cost = totals.drafting_cost + totals.judge_cost
    failures = _failures(totals)
    return [
        f"- Invalid citations: {rate} ({totals.invalid} of {totals.sentences} sentences),"
        " threshold 0 %",
        f"- Form mismatches: {totals.mismatched} of {totals.checked} answers, threshold 0",
        f"- Judge kappa: {kappa} ({matching} of {len(totals.pairs)} verdicts match the labels),"
        f" threshold {KAPPA_THRESHOLD}",
        f"- Short titles: {totals.short} of {totals.titles} answers expected as a short title,"
        " threshold all",
        f"- Unsaid words: {totals.said} letters say one, threshold 0",
        f"- Openings: {totals.opened} of {totals.openings} letters open on the company fact"
        " expected, threshold all",
        f"- Cost: ${cost:.4f} in all, Drafting ${totals.drafting_cost:.4f}, judge"
        f" ${totals.judge_cost:.4f}",
        f"- Runs: {totals.drafting_runs} Drafting ({DRAFTING_MODEL}), {totals.judge_runs} judge"
        f" ({JUDGE_MODEL}), {totals.failed} failed",
        "",
        "Passed." if not failures else f"Failed: {'; '.join(failures)}.",
    ]
