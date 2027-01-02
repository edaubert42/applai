"""A by-hand application (« À la main »): the candidate adds an offer by its URL to apply to it
themselves, applAI only generating its texts.

add() finds the offer by its exact URL, as POST /api/offers does, or adds it, origin manual. An
offer still new is described at once, from its page (watch.details.describe_offer) or from the
text pasted; a page read only by the extension (unless its ATS's API gives its text) or
LinkedIn's reader asks for its text. A pasted
offer with no logo, whose company has none in logos/, gets one from its company's site
(company_site); none when the text names no such site or no download works. The offer
is then accepted, no triage, no label, and its application marked by_hand_at, in one transaction.
An offer whose application applAI created and never got further with (created, no form read) is
taken over: its application is only marked by_hand_at, no state moves, what its form step
recorded stays; any other application answers Taken.
No agent of the pipeline runs on it: each agent's entry point refuses it or skips it. The
candidate applies outside applAI and records the send (applai.form.validation.mark_sent_outside;
ADR 0003).

Until then, generate() drafts its letter or a pasted question's answer, one at a time, with
Drafting's rules (applai.texts.drafting.draft_items), each a field of its form_fields as no form was
read, a question's within its max_chars, DEFAULT_CHARS when the candidate gives none. Each is
sent the application's other texts, not to retell them (applai.texts.draft.agent). Its
DraftAnswer, the last version only, is rewritten as in Correct. No state moves.

It is by hand until the candidate resumes it (applai.apply.copilot_tab): once its tab is given,
hand_over() makes it copilot's for good, its texts kept for its form.
"""

import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal, cast

import httpx2
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import CursorResult, Engine, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentRunner
from applai.database import hold_write_lock
from applai.headline import CONTRACT_WORD, headline_problem
from applai.models import NO_FIELD, Application, DraftAnswer, Offer, OfferOrigin, OfferState
from applai.orchestrator import Actor, ApplicationState, move
from applai.profile import Profile
from applai.text import GENDER_MARKER, names_company, slugify, without_gender_marker
from applai.texts import drafting
from applai.texts.capture import ATS_HOSTS, BOARD_HOSTS
from applai.texts.cv import Lang, offer_language
from applai.texts.draft.agent import AGENT as DRAFTING
from applai.texts.draft.agent import prompt_edits, prompt_writing_rules, prompt_written
from applai.texts.draft.answer import COVER_LETTER, QUESTION, AnswerStatus, greeting_language
from applai.texts.draft.checks import DraftingError
from applai.texts.draft.judge import judge_answers
from applai.texts.draft.opening import flag_opening
from applai.texts.drafting import drafts_open
from applai.texts.gate.decision import NotFound
from applai.texts.letter import render_letter
from applai.texts.pdf.printing import RenderedCv
from applai.watch.ats import is_ats_host
from applai.watch.details import (
    EXTENSION_SITES,
    PageError,
    describe_offer,
    on_linkedin,
    read_by_extension,
)
from applai.watch.match.offer import offer_at
from applai.watch.page.ats_api import ats_api
from applai.watch.page.logos import LOGOS_DIR, cached_logo, download_logo, site_logos

BY_HAND = "refused_by_hand"  # a code: the extension and the web app word it
NOT_BY_HAND = "Seule une candidature à la main, pas encore envoyée, a des textes à générer."
LETTER_LABEL = "Lettre de motivation"  # its field's, a file, as Drafting reads a letter asked so
DEFAULT_CHARS = 600  # a question's max_chars when the candidate gives none
UNREADABLE = (
    "applAI n'a pas pu lire la page de l'offre : colle son texte, avec son intitulé et son"
    " entreprise."
)
# Hosts of a pasted text that are no company's site, besides LinkedIn's and the ATS's.
JOB_BOARDS = (*EXTENSION_SITES, *BOARD_HOSTS, *ATS_HOSTS, "lnkd.in", "indeed.com", "indeed.fr",
              "glassdoor.com", "glassdoor.fr", "apec.fr", "francetravail.fr", "pole-emploi.fr",
              "lesjeudis.com", "cadremploi.fr", "monster.fr", "monster.com")  # fmt: skip
_SITE = re.compile(r"\bhttps?://[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.IGNORECASE)  # up to its host


class Added(BaseModel):
    """The by-hand application, its offer's title and company, the offer's language, and the
    CV's title: the role cut out of the offer's title (role_of), none when it is no headline."""

    application_id: int
    title: str
    company: str
    language: Lang
    cv_title: str | None


class Unreadable(Exception):
    """The offer's page cannot be read: the candidate pastes its text."""


class Taken(Exception):
    """The offer already has an application: detail names it."""

    def __init__(self, offer: Offer, application: Application) -> None:
        self.detail: dict[str, Any] = {"taken": {
            "offer_id": offer.id, "application_id": application.id, "state": application.state,
            "title": offer.title, "company": offer.company}}  # fmt: skip
        super().__init__(f"offer {offer.id} has application {application.id}")


def add(
    session: Session,
    user_id: int,
    url: str,
    pasted: tuple[str, str, str] | None,
    data_dir: Path,
    http: httpx2.Client | None,
    now: datetime,
) -> Added:
    """Add the by-hand application of the offer at url, or take over its application still
    created with no form read; pasted: its title, company and text.
    Writes in the caller's session and does not commit. Raises Unreadable, Taken, the
    orchestrator's TransitionError, or IntegrityError when the same URL was added meanwhile;
    then the caller rolls back and nothing is kept. Nothing is written before the page is read."""
    offer = offer_at(session, user_id, url)
    created = offer is None
    if offer is not None:
        application = session.scalar(select(Application).where(Application.offer_id == offer.id))
        if application is not None:
            if not _taken_over(session, application, now):
                raise Taken(offer, application)
            return _added(application, offer)
    else:
        offer = Offer(user_id=user_id, url=url, title=url, company="", origin=OfferOrigin.MANUAL)
        session.add(offer)
    if offer.state in (None, OfferState.NEW):  # None: not yet inserted, new by default
        if pasted is not None:
            offer.title, offer.company, offer.description = pasted
            _site_logo(offer, data_dir, http)
        elif http is None or on_linkedin(url) or (read_by_extension(url) and not ats_api(url)):
            raise Unreadable(url)
        else:
            html = "" if read_by_extension(url) else None  # its page not read: its ATS's API only
            try:
                describe_offer(session, offer, data_dir, http, html, refuse_sign_in=True)
            except PageError:
                raise Unreadable(url) from None
    if created:  # SQLite lets one writer through: a rival added meanwhile is seen from here on
        session.flush()
        rival = offer_at(session, user_id, url, other_than=offer.id)
        if rival is not None:  # the same offer, in another form, added meanwhile
            _refuse_if_taken(session, rival)
            raise IntegrityError(None, None, Exception("added meanwhile"))
    move(session, offer, OfferState.ACCEPTED, Actor.CANDIDATE)
    application = session.scalars(select(Application).where(Application.offer_id == offer.id)).one()
    application.by_hand_at = now
    return _added(application, offer)


def company_site(text: str, company: str) -> str | None:
    """The company's site in a pasted text, its scheme and host: the text's first URL that is not
    LinkedIn's, a job board's or an ATS's, when its host holds the company's slug (pigment.com
    for Pigment); else none, never another company's logo."""
    slug = slugify(company)
    for match in _SITE.finditer(text):
        site = match[0].lower()
        host = site.split("://", 1)[1]
        if on_linkedin(site) or is_ats_host(host):
            continue
        if not any(host == board or host.endswith(f".{board}") for board in JOB_BOARDS):
            return site if slug and slug in host else None
    return None


def _site_logo(offer: Offer, data_dir: Path, http: httpx2.Client | None) -> None:
    """Download a pasted offer's logo from its company's site (company_site), unless it has one
    or its company has one in logos/. A download that fails leaves it none."""
    logos = data_dir / LOGOS_DIR
    site = company_site(offer.description or "", offer.company)
    if http is None or offer.logo or site is None or cached_logo(offer.company, logos):
        return
    offer.logo = download_logo(http, offer.company, site_logos(http, site), logos)


def _taken_over(session: Session, application: Application, now: datetime) -> bool:
    """Mark by hand at now an application applAI created and never got further with: created,
    no form read, not by hand, nor resumed since it was. One conditional UPDATE, so a take-over or
    a form stored meanwhile wins; then the application is read again for Taken to name its state.
    A tab asked for before (applai.apply.copilot_tab) is asked no more."""
    result = session.execute(
        update(Application)
        .where(Application.id == application.id, Application.state == ApplicationState.CREATED,
               Application.by_hand_at.is_(None), Application.form_fields.is_(None),
               Application.by_hand_until.is_(None))
        .ordered_values((Application.by_hand_at, now), (Application.resume_asked_at, None))
        .execution_options(synchronize_session=False)
    )  # fmt: skip
    session.refresh(application)
    return cast(CursorResult[Any], result).rowcount == 1


def _added(application: Application, offer: Offer) -> Added:
    language, cv_title = defaults(offer)
    return Added(
        application_id=application.id,
        title=offer.title,
        company=offer.company,
        language=language,
        cv_title=cv_title,
    )


def _refuse_if_taken(session: Session, offer: Offer) -> None:
    application = session.scalar(select(Application).where(Application.offer_id == offer.id))
    if application is not None:
        raise Taken(offer, application)


_TITLE_PARTS = re.compile(r"\s+[-\N{EN DASH}|]\s+|,\s+")
_BRACKETED = re.compile(r"\(.*\)|\[.*\]")
_EMOJI = {"So", "Cf"}  # symbols (flags included) and the joiner; "\N{VARIATION SELECTOR-16}" apart


def role_of(title: str, company: str) -> str | None:
    """The role cut out of an offer's title, none when it is no headline: the title without emoji,
    split on a spaced hyphen, en dash or bar, and on a comma; its parts that are a contract word, a
    gender marker, a tag in brackets or the company's name skipped; the first part left, without
    its gender marker, when headline_problem accepts it."""
    plain = "".join(
        char for char in title if unicodedata.category(char) not in _EMOJI and char != "️"
    )
    for part in (part.strip() for part in _TITLE_PARTS.split(plain)):
        if not (
            CONTRACT_WORD.search(part)
            or _BRACKETED.fullmatch(part)
            or not GENDER_MARKER.sub("", part).strip(" ()[]")
            or names_company(part, company)
        ):
            role = without_gender_marker(part)
            return None if headline_problem(role, company) else role
    return None


def defaults(offer: Offer) -> tuple[Lang, str | None]:
    """The offer's language, as Drafting's, and the CV's title: the role cut out of the offer's
    title (role_of), none when it is no headline."""
    return (
        offer_language(offer.title, offer.description, ("fr", "en")),
        role_of(offer.title, offer.company),
    )


class Item(BaseModel):
    """What to generate, in the language chosen: the letter, or a question's answer."""

    model_config = ConfigDict(extra="forbid")

    kind: Literal["cover_letter", "question"]
    language: Lang
    label: str | None = Field(None, max_length=2000)
    max_chars: int | None = Field(None, ge=1, le=20_000)

    @model_validator(mode="after")
    def _what_each_kind_needs(self) -> "Item":
        self.label = (self.label or "").strip() or None
        if (self.kind == QUESTION) != (self.label is not None):
            raise ValueError("a question, and only a question, has a label")
        if self.kind == COVER_LETTER and self.max_chars is not None:
            raise ValueError("only a question has max_chars")
        return self


class NotByHand(Exception):
    """The application is not by hand, or was sent or dropped: NOT_BY_HAND."""


def _with_item(fields: list[dict[str, Any]], item: Item) -> tuple[list[dict[str, Any]], int]:
    """The fields with the item's, and its index: the letter's or the same question's, or new.
    A question with no max_chars takes DEFAULT_CHARS; the letter, none."""
    letter = item.kind == COVER_LETTER
    field: dict[str, Any] = {"label": LETTER_LABEL if letter else item.label,
                             "type": "file" if letter else "textarea"}  # fmt: skip
    if not letter:
        field["max_chars"] = item.max_chars or DEFAULT_CHARS
    same = (i for i, f in enumerate(fields)
            if f["type"] == field["type"] and (letter or f["label"] == field["label"]))  # fmt: skip
    index = next(same, len(fields))
    return [*fields[:index], field, *fields[index + 1 :]], index


def generate(
    runner: AgentRunner,
    database: Engine,
    user_id: int,
    application_id: int,
    item: Item,
    profile: Profile,
) -> None:
    """Generate the item of a by-hand application not yet sent, replacing its last version,
    pending, and keep the language chosen as the application's (copilot_language).

    Under Drafting's lock: AlreadyRunning while Drafting runs on it. Raises NotFound, NotByHand,
    and any failure (a failed run, a fact it may not cite, a text too long), kept as its
    draft_error while its previous version, fields and language stay. No session is held open
    while the agents run."""
    with runner.lock(DRAFTING, application_id=application_id):
        with Session(database) as session:
            hold_write_lock(session)  # a tab posted now (copilot_tab) is read, or sees this run
            application = session.get(Application, application_id)
            if application is None or application.user_id != user_id:
                raise NotFound(application_id)
            if application.by_hand_at is None or not drafts_open(application):
                raise NotByHand(application_id)
            offer = session.get_one(Offer, application.offer_id)
            sent = {"title": offer.title, "company": offer.company,
                    "description": offer.description}  # fmt: skip
            fields, index = _with_item(application.form_fields or [], item)
            rules = prompt_writing_rules(session, user_id)
            edits = prompt_edits(session, user_id)
            written = prompt_written(session, application_id, index)
        letter = item.kind == COVER_LETTER
        items: tuple[list[int], int | None] = ([], index) if letter else ([index], None)
        try:
            [row] = drafting.draft_items(runner, database, offer.id, application_id, sent, fields,
                                         profile, items, rules, edits, item.language,
                                         written)  # fmt: skip
        except Exception as error:  # these messages hold no candidate data
            known = isinstance(error, AgentError | DraftingError)
            error_text = str(error) if known else type(error).__name__
            drafting.record_failure(database, application_id, error_text)
            raise
        judge_answers(runner, database, offer.id, application_id, [row], profile, fields,
                      offer.company)  # fmt: skip
        with Session(database) as session, session.begin():
            application = session.get_one(Application, application_id)
            if not drafts_open(application):
                raise DraftingError(f"Application {application_id} moved while it was generated.")
            query = select(DraftAnswer).where(DraftAnswer.application_id == application_id,
                                              DraftAnswer.field_index == index)  # fmt: skip
            answer = session.scalar(query) or DraftAnswer(
                user_id=user_id, application_id=application_id, field_index=index)  # fmt: skip
            take_draft(answer, row)
            session.add(answer)
            flag_opening(session, answer, profile)
            application.form_fields, application.copilot_language = fields, item.language
            application.draft_error = None


def take_draft(answer: DraftAnswer, row: DraftAnswer) -> None:
    """Make row, just drafted and not stored, answer's last version: pending, unless Drafting
    stored it otherwise (missing, cleared)."""
    for name in ("agent_run_id", "kind", "label", "sentences", "text", "missing",
                 "base_answer", "judge_issues", "formal"):  # fmt: skip
        setattr(answer, name, getattr(row, name))
    answer.status, answer.edited_text = row.status or AnswerStatus.PENDING, None


def hand_over(session: Session, application: Application, now: datetime) -> None:
    """Make an application by hand copilot's for good, the tab it was resumed in given
    (applai.apply.copilot_tab), in the caller's transaction, which holds the database's write lock.

    Its texts stay as they are, in no field until its form is read
    (applai.texts.draft.kept_texts): the fields they were written for are no form's. A tab and an
    error from before are forgotten."""
    application.copilot_language = resumed_language(session, application)
    application.by_hand_at, application.by_hand_until = None, now
    application.form_fields = application.draft_error = None
    application.copilot_tab_id = application.lock_tab = application.lock_set_at = None
    texts = update(DraftAnswer).where(DraftAnswer.application_id == application.id)
    session.execute(texts.values(field_index=NO_FIELD))


def resumed_language(session: Session, application: Application) -> Lang:
    """The language an application by hand goes on in: the one its letter was drafted in, whatever
    a question generated since was, else its last text's, else the offer's."""
    offer, letter = session.get_one(Offer, application.offer_id), _letter(session, application)
    drafted = greeting_language(letter.text) if letter is not None else None
    chosen = drafted or application.copilot_language
    return offer_language(offer.title, offer.description, ("fr", "en"), chosen)


def letter_pdf(
    session: Session, application: Application, profile: Profile, day: date
) -> RenderedCv | None:
    """Its letter's last version laid out in its language, dated day; none before a letter."""
    made = letter_made(session, application)
    if made is None:
        return None
    offer = session.get_one(Offer, application.offer_id)
    return render_letter(
        profile,
        offer.company,
        offer.title,
        offer.description,
        *made,
        day,
        offer.address,
        offer.url,
    )


def letter_made(session: Session, application: Application) -> tuple[str, Lang] | None:
    """What its letter is laid out from: its last version's text and its language; none before
    a letter. The profile and the day are not part of it."""
    letter = _letter(session, application)
    if letter is None:
        return None
    offer = session.get_one(Offer, application.offer_id)
    chosen = application.copilot_language
    lang = offer_language(offer.title, offer.description, ("fr", "en"), chosen)
    return letter.edited_text or letter.text, lang


def _letter(session: Session, application: Application) -> DraftAnswer | None:
    query = select(DraftAnswer).where(DraftAnswer.application_id == application.id,
                                      DraftAnswer.kind == COVER_LETTER)  # fmt: skip
    return session.scalar(query)
