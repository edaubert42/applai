"""applai check: Review on the files made outside applAI, before applai sent keeps them.

check() runs code checks (sent_problems) and the Review agent (applai.form.review_form) on the
CV's title line and the letter's text, read from their PDFs, and the SentAnswers. With no
blocking problem it records each file's SHA-256 (record_checked), which applai sent requires;
a failed agent records none. Never sends (ADR 0003)."""

import io
import json
import re
from pathlib import Path
from typing import Any

from pypdf import PdfReader
from pypdf.errors import PyPdfError
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner, AgentSpec
from applai.form import review_form as review
from applai.form import sent as kept
from applai.form.fill_files import LETTER_PREFIX, Slot, letter_language
from applai.form.review.problems import ReviewProblem
from applai.headline import CONTRACT_WORD, suggested
from applai.models import Offer
from applai.offers.contract import offer_contract_type
from applai.offers.triage import prompt_facts
from applai.profile import Identity, Profile
from applai.text import GENDER_MARKER, fold
from applai.texts.cv import HEADLINE_SUFFIXES, Lang, cv_name


def check(
    runner: AgentRunner, engine: Engine, user_id: int, profile: Profile, offer_url: str,
    files: dict[Slot, Path], answers: Path | None = None,
) -> list[ReviewProblem]:  # fmt: skip
    """Review the files for the application of the offer at offer_url: the problems, the code's
    first. SentError for a file applai sent would refuse, or when the Review agent fails."""
    return check_read(runner, engine, user_id, profile, offer_url, kept.read_files(files, answers))


def check_read(
    runner: AgentRunner, engine: Engine, user_id: int, profile: Profile, offer_url: str,
    read: dict[str, tuple[Path, bytes]],
) -> list[ReviewProblem]:  # fmt: skip
    """check() on files read as kept.read_files reads them: by their kept name, the file each
    is named as and its bytes. The by-hand screen's check gives the bytes it renders."""
    with Session(engine) as session:
        application = kept.application_of(session, user_id, offer_url)
        offer = session.get_one(Offer, application.offer_id)
        lang = letter_language(offer, application)
        contract = offer_contract_type(offer.title, offer.contract, offer.description)
        application_id, offer_id, company = application.id, offer.id, offer.company
        payload: dict[str, Any] = {
            "offer": {"title": offer.title, "company": offer.company,
                      "description": offer.description},
            "profile": {"identity": profile.identity.for_model(),  # as review_form gives them
                        "targets": profile.targets.model_dump(mode="json", exclude_none=True),
                        "facts": [{"id": f.id, "text": f.text} for f in prompt_facts(profile)]},
        }  # fmt: skip
    attached: dict[str, Any] = {}
    for slot, (source, content) in ((s, read[n]) for s, n in kept.FILES.items() if n in read):
        attached[slot] = {"file": source.name} | (
            {"title_line": title_line(source, content, profile.identity)} if slot == "cv"
            else {"text": "\n".join(_pages(source, content))}
        )  # fmt: skip
    answers = read.get(kept.ANSWERS)
    sent = kept.SentAnswers.model_validate_json(answers[1]) if answers else None
    payload["attachments"] = attached
    payload["sent_answers"] = sent.model_dump(exclude={"notes"}) if sent else None  # not sent
    found = sent_problems(attached, sent, profile.identity, company, contract, lang)
    spec = AgentSpec(
        name=review.AGENT, model=review.REVIEW_MODEL, effort=review.REVIEW_EFFORT,
        system_prompt=review.SYSTEM_PROMPT, json_schema=review.PROBLEMS_SCHEMA,
        input=json.dumps(payload, ensure_ascii=False, indent=2),
    )  # fmt: skip
    try:
        result = runner.run_agent(spec, database=engine, offer_id=offer_id,
                                  application_id=application_id)  # fmt: skip
    except AgentError as error:
        raise kept.SentError(f"{error}: nothing is recorded, run applai check again.") from error
    problems: list[ReviewProblem] = []
    proposed = suggested(result.output["problems"], company)
    for problem in [*found, *map(ReviewProblem.model_validate, proposed)]:
        if problem not in problems:  # once each, the code's first
            problems.append(problem)
    if not any(problem.severity == "blocking" for problem in problems):
        kept.record_checked(engine, application_id, [content for _, content in read.values()])
    return problems


def title_line(source: Path, content: bytes, identity: Identity) -> str:
    """The CV's title line: the first line of page 1 that is not the candidate's name."""
    name = fold(f"{identity.first_name} {identity.last_name}")
    lines = (line.strip() for line in _pages(source, content)[0].splitlines())
    return next((line for line in lines if line and fold(line) != name), "")


def _pages(source: Path, content: bytes) -> list[str]:
    """The text of each page, at least one."""
    try:
        return [page.extract_text() for page in PdfReader(io.BytesIO(content)).pages] or [""]
    except (PyPdfError, ValueError) as error:
        raise kept.SentError(f"{source} cannot be read as a PDF.") from error


def sent_problems(
    attached: dict[str, Any], sent: kept.SentAnswers | None, identity: Identity, company: str,
    contract: str | None, lang: Lang,
) -> list[ReviewProblem]:  # fmt: skip
    """Code checks, each blocking: the CV's title line ends with the offer contract's suffix and,
    before it, holds no gender marker, company name or contract word; the files are named as
    applAI names them; no text sent holds a gender marker."""
    found: list[ReviewProblem] = []

    def block(field: str, message: str) -> None:
        found.append(ReviewProblem(severity="blocking", field=field, message=message))

    texts: list[tuple[str, str]] = []
    if cv := attached.get("cv"):
        # The CV's language may differ from the letter's, and an offer naming no contract gets the
        # profile's target (chosen_source): any language's suffix, or none, when contract is None.
        line = cv["title_line"]
        suffixes = [s for (kind, _), s in HEADLINE_SUFFIXES.items() if contract in (None, kind)]
        suffix = next((s for s in suffixes if line.endswith(s)), "")
        title, name = line.removesuffix(suffix), re.escape(company.strip())
        if not line:
            block("CV", "no title line is read on page 1")
        elif not suffix and contract and suffixes:
            block("CV", f"the title line {line!r} does not end with {' or '.join(suffixes)!r}")
        if name and re.search(rf"(?<!\w){name}(?!\w)", title, re.IGNORECASE):
            block("CV", f"the title line {line!r} holds the company's name")
        if CONTRACT_WORD.search(title):
            block("CV", f"the title line {line!r} holds a contract word besides {suffix!r}")
        texts.append(("CV", title))
        if cv["file"] != (expected := cv_name(identity)):
            block("CV", f"the file is named {cv['file']}: name it {expected}")
    if letter := attached.get("cover_letter"):
        texts.append(("Lettre", letter["text"]))
        if letter["file"] != (expected := cv_name(identity, LETTER_PREFIX[lang])):
            block("Lettre", f"the file is named {letter['file']}: name it {expected}")
    if sent:
        texts += [("Lettre", sent.letter or "")] + [(q.label, q.answer) for q in sent.questions]
        texts += [(field.label, field.value) for field in sent.fields]
    for field, text in texts:
        if GENDER_MARKER.search(text):
            block(field, "holds a gender marker")
    return found
