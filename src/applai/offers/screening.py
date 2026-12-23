"""The first screening, by code, before any model reads an offer.

It sets aside what clearly does not fit and lets through everything it is unsure about:
a field the offer does not give (null) never sets it aside. A rule is one of
`title_word:<word>`, `contract`, `years`, `location`, `already_applied`, `fixed_term`,
`seniority`, `hands_on`, `selling`, `training` or `ai_core`, kept on the offer. A passing offer
stays new (the next stage is another issue's); it may carry a note for Triage to mark it down.

The offer's page fills fields screening had not seen, and only Triage reads a CDD's length, the
seniority sought, whether the person hired builds, sells or trains and whether AI is the core of
the job, so screen_triaged() runs the rules again after Triage, with a CDD shorter than the
targets' minimum, a senior or confirmed profile sought, for a hands-on-only profile a job that
only manages, for a no-selling profile a selling job, for a no-training profile a trainer job and
for an AI-core-only profile a job whose core is not AI as six more: the offer then moves
described → screened_out, by Watch. A rule added to profile.yaml reaches the offers already
waiting: rescreen_waiting() at startup and at each scan, when the file changed; already_applied,
which a send can make true, at every scan.

An offer whose page is not read yet has its URL for title: the title rule skips it, and
screen_read_title() runs it on the title the page gave, before Triage.

An excluded title word is not matched in a part of the title (split on a spaced hyphen, en
dash or bar) that names the offer's company: « Brightlake Data & AI » is an entity, not a role.

Locations are free text as the source gives them. A postcode is found first, else the name
of a commune of Île-de-France (geo/idf_communes.csv), whole, accents and case ignored.
"""

import csv
import re
from collections.abc import Collection
from functools import cache
from importlib.resources import files
from pathlib import Path
from weakref import WeakKeyDictionary

from sqlalchemy import Engine, and_, select
from sqlalchemy.orm import Session

from applai.models import LOCAL_USER_ID, Offer, OfferOrigin, OfferState
from applai.orchestrator import TransitionError
from applai.profile import PROFILE_FILE, Profile, ProfileError, load_profile
from applai.text import fold, has_words, names_company
from applai.watch.aside import REMOTE, set_aside

ALREADY_APPLIED = (
    "already_applied"  # the same title at the same company, applied to (applai.offers.earlier)
)
_profile_seen: WeakKeyDictionary[Engine, int] = WeakKeyDictionary()  # profile.yaml's mtime_ns
GRANDE_COURONNE = "grande_couronne"
_GRANDE_COURONNE_DEPARTMENTS = {"77", "78", "91", "95"}
_ILE_DE_FRANCE_DEPARTMENTS = {"75", "92", "93", "94"} | _GRANDE_COURONNE_DEPARTMENTS

FIXED_TERM = "fixed_term"
SENIORITY = "seniority"
# The levels of the profile sought, as Triage reads them, that set an offer aside, as the
# same word in its title would.
SCREENED_SENIORITIES = ("senior", "confirmed")
# An offer Triage reads as only managing, for a profile with triage.hands_on_only.
HANDS_ON = "hands_on"
# An offer Triage reads as a selling job, for a profile with triage.no_selling.
SELLING = "selling"
# An offer Triage reads as a trainer job, for a profile with triage.no_training.
TRAINING = "training"
# An offer Triage reads as a job whose core is not AI, for a profile with triage.ai_core_only.
AI_CORE = "ai_core"
# The wording a source gives a contract, folded, and what it means; anything else is unknown.
CONTRACTS = {
    "cdi": "permanent",
    "freelance": "freelance",
    "independant": "freelance",
    "cdd": FIXED_TERM,
    "stage": "internship",
    "alternance": "apprenticeship",
    # schema.org's employmentType, as a page's JSON-LD gives it; FULL_TIME and PART_TIME say
    # nothing about the contract.
    "intern": "internship",
    "temporary": FIXED_TERM,
    "contractor": "freelance",
}

_POSTCODE = re.compile(r"(?<!\d)(0[1-9]|[1-8]\d|9[0-5]|97)\d{3}(?!\d)")


@cache
def _communes() -> tuple[re.Pattern[str], dict[str, str]]:
    """A pattern finding any commune name in folded text, and each name's department."""
    text = files("applai").joinpath("geo/idf_communes.csv").read_text(encoding="utf-8")
    department = {
        fold(row["commune"]): row["department"] for row in csv.DictReader(text.splitlines())
    }
    names = sorted(department, key=len, reverse=True)  # the longest name first
    pattern = re.compile(r"(?<![a-z0-9])(" + "|".join(map(re.escape, names)) + r")(?![a-z0-9])")
    return pattern, department


def _department(location: str) -> str | None:
    """The department a location is in, or None when it names neither a postcode nor a commune."""
    postcode = _POSTCODE.search(location)
    if postcode:
        return postcode.group(1)
    pattern, department = _communes()
    commune = pattern.search(fold(location))
    return department[commune.group(1)] if commune else None


def screen_offer(
    session: Session,
    offer: Offer,
    profile: Profile,
    applied_statuses: Collection[str] = (),
) -> str | None:
    """Screen a new offer: set it aside with its rule, or let it through with its note.

    The old workflow's offers with a Notion status in applied_statuses count, with the ones
    applAI sent, for already_applied. Returns the rule that set the offer aside, None if it
    passes. Writes in the caller's session and does not commit.
    """
    from applai.offers.earlier import (
        already_applied,  # here: earlier -> notion -> details -> screening
    )

    rule = _rule_against(offer, profile)
    if rule is None and already_applied(session, offer, applied_statuses):
        rule = ALREADY_APPLIED
    if rule:
        set_aside(session, offer, rule)
        return rule
    offer.screen_note = _note(offer, profile)
    return None


def screen_triaged(
    session: Session,
    offer: Offer,
    profile: Profile,
    fixed_term_months: int | None,
    seniority: str | None,
    hands_on: bool | None,
    sells: bool | None,
    trains: bool | None,
    ai_core: bool | None,
) -> str | None:
    """Screen a described offer again after Triage, with the CDD length, the seniority,
    whether the person hired builds, whether they sell, whether they train and whether AI is
    the core of the job, as Triage read them.

    Returns the rule that set the offer aside, None if it passes. Writes in the caller's
    session and does not commit.
    """
    from applai.offers.earlier import (
        already_applied,  # here: earlier -> notion -> details -> screening
    )

    rule = _rule_against(offer, profile)
    # applAI's sends only: the old workflow's statuses come with the next rescreen_waiting().
    if rule is None and already_applied(session, offer, ()):
        rule = ALREADY_APPLIED
    if rule is None and too_short(profile, fixed_term_months):
        rule = FIXED_TERM
    if rule is None and seniority in SCREENED_SENIORITIES:
        rule = SENIORITY
    if rule is None and profile.triage.hands_on_only and hands_on is False:
        rule = HANDS_ON
    if rule is None and profile.triage.no_selling and sells is True:
        rule = SELLING
    if rule is None and profile.triage.no_training and trains is True:
        rule = TRAINING
    if rule is None and profile.triage.ai_core_only and ai_core is False:
        rule = AI_CORE
    if rule:
        set_aside(session, offer, rule)
    return rule


def rescreen_waiting(engine: Engine, data_dir: Path | str) -> int:
    """Screen every triaged or later offer again when profile.yaml changed since the last time;
    otherwise for already_applied only, which a send since then can make true.

    The last time is kept in memory, per engine: at startup the file always counts as changed.
    A profile that cannot be read screens nothing and is tried again next time (a scan reports
    it). An offer another session moved meanwhile is left as it is. Returns how many offers
    were set aside.
    """
    path = Path(data_dir) / PROFILE_FILE
    try:
        stamp = path.stat().st_mtime_ns
        changed = _profile_seen.get(engine) != stamp
        profile = load_profile(data_dir)
    except (OSError, ProfileError):
        return 0
    from applai.offers.earlier import (
        already_applied,  # here: earlier -> notion -> details -> screening
    )
    from applai.watch.notion import applied_statuses

    statuses = applied_statuses(data_dir)
    set_aside_count = 0
    with Session(engine) as session:
        waiting = session.scalars(
            select(Offer).where(
                Offer.user_id == LOCAL_USER_ID,
                Offer.state.in_([OfferState.TRIAGED, OfferState.LATER]),
                ~and_(Offer.origin == OfferOrigin.OLD_WORKFLOW, Offer.notion_status.in_(statuses)),
            )
        ).all()
        for offer in waiting:
            rule = _rule_against(offer, profile) if changed else None
            if rule is None and already_applied(session, offer, statuses):
                rule = ALREADY_APPLIED
            if rule is None:
                continue
            try:
                set_aside(session, offer, rule)
                session.commit()
                set_aside_count += 1
            except TransitionError:  # the candidate decided first
                session.rollback()
    _profile_seen[engine] = stamp
    return set_aside_count


def too_short(profile: Profile, fixed_term_months: int | None) -> bool:
    """Whether a CDD of this length, None when unknown, is under the targets' minimum."""
    minimum = profile.targets.fixed_term_min_months
    if minimum is None or fixed_term_months is None:
        return False
    return fixed_term_months < minimum


def contracts(wording: str | None) -> set[str]:
    """What a contract's wording means, for each of its comma-separated parts applAI knows."""
    parts = (fold(part) for part in (wording or "").split(","))
    return {CONTRACTS[part] for part in parts if part in CONTRACTS}


_TITLE_SEPARATOR = re.compile(r" (?:-|\N{EN DASH}|\|) ")


def _title_without_company(offer: Offer) -> str:
    """The title, less each part between separators that names the offer's company; a title
    with no separator is kept whole."""
    parts = _TITLE_SEPARATOR.split(offer.title)
    if len(parts) == 1:
        return offer.title
    return " - ".join(part for part in parts if not names_company(part, offer.company))


def title_unread(offer: Offer) -> bool:
    """Whether the offer's page was not read yet: its title is still empty or its URL."""
    return offer.title in ("", offer.url)


def _title_rule(offer: Offer, profile: Profile) -> str | None:
    """The title rule against the offer's title; none while the title is unread, since a URL's
    words are not the offer's (« Chief-of-Staff » in the URL of an AI engineer's page)."""
    if title_unread(offer):
        return None
    title = _title_without_company(offer)
    for word in profile.triage.exclude_title_words:
        if has_words(title, word) and not any(
            has_words(title, phrase) for phrase in profile.triage.exceptions_to(word)
        ):
            return f"title_word:{word}"
    return None


def screen_read_title(engine: Engine, offer_id: int, profile: Profile) -> str | None:
    """Set a described offer aside on the title its page gave, before Triage reads it.

    Returns the rule that set it aside, None if the offer passes, is not described or was moved
    meanwhile by another session (the offer is left as it is).
    """
    with Session(engine) as session:
        offer = session.get_one(Offer, offer_id)
        if offer.state != OfferState.DESCRIBED:
            return None
        rule = _title_rule(offer, profile)
        if rule is None:
            return None
        try:
            set_aside(session, offer, rule)
            session.commit()
        except TransitionError:  # the candidate decided first
            session.rollback()
            return None
        return rule


def _rule_against(offer: Offer, profile: Profile) -> str | None:
    rule = _title_rule(offer, profile)
    if rule:
        return rule
    # Folded on both sides: fold turns fixed_term into "fixed term".
    targeted = {fold(contract) for contract in profile.targets.contracts}
    known = {fold(contract) for contract in contracts(offer.contract)}
    if known and known.isdisjoint(targeted):
        return "contract"
    if (
        offer.years_required is not None
        and offer.years_required > profile.triage.max_years_required
    ):
        return "years"
    if offer.work_mode in {"hybrid", "onsite"} and offer.location:
        department = _department(offer.location)
        if department and department not in _ILE_DE_FRANCE_DEPARTMENTS:
            return "location"
    return None


def _note(offer: Offer, profile: Profile) -> str | None:
    if offer.work_mode == REMOTE:
        return REMOTE
    stretch = {fold(location) for location in profile.triage.stretch_locations}
    targeted = {fold(location) for location in profile.targets.locations}
    if (
        offer.location
        and fold("Grande Couronne") in stretch - targeted
        and _department(offer.location) in _GRANDE_COURONNE_DEPARTMENTS
    ):
        return GRANDE_COURONNE
    return None
