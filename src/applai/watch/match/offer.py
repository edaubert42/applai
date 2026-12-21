"""Whether two offers or two companies are one, whatever the site or the database they come from.

Two offers are one when they share a LinkedIn job id, a JobTeaser offer uuid (on any subdomain)
or a Workday requisition (watch.ats), else the same origin, path and query (same_form_url).
Two companies are one when their folded names meet: accents, case, dots in abbreviations and
legal suffixes (SAS, Inc, ...) do not matter, and a client in parentheses ("Agency (client:
Acme)") is a name of the company too.
"""

import re
import unicodedata
from urllib.parse import urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.models import Offer
from applai.watch.ats import workday_offer
from applai.watch.details import on_jobteaser, on_linkedin

_LINKEDIN_JOB = re.compile(r"^/(?:comm/)?jobs/view/(?:[^/]+-)?(\d+)/?$")
_JOBTEASER_OFFER = re.compile(
    r"/job-offers/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE
)
_LEGAL_SUFFIXES = frozenset({"sas", "sa", "sarl", "inc", "ltd", "gmbh"})
_PAREN = re.compile(r"\(([^)]*)\)")
_DOT_ABBREV = re.compile(r"\b([a-z])\.(?=[a-z]\b)")
_GENDER_MARKER = re.compile(r"\b(?:h|f|m)(?:\s*[/\-]\s*(?:h|f|m|x)){1,2}\b")


def _linkedin_job_id(url: str) -> str | None:
    if not on_linkedin(url):
        return None
    match = _LINKEDIN_JOB.match(urlsplit(url).path)
    return match.group(1) if match else None


def _jobteaser_offer(url: str) -> str | None:
    match = _JOBTEASER_OFFER.search(urlsplit(url).path) if on_jobteaser(url) else None
    return match.group(1).lower() if match else None


def _form_key(url: str) -> tuple[str, str, int | None, str, str]:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    port = parts.port or {"http": 80, "https": 443}.get(scheme)
    return (scheme, (parts.hostname or "").lower(), port, parts.path.rstrip("/"), parts.query)


def same_form_url(a: str, b: str) -> bool:
    """Whether two URLs are the same form: same origin, path and query, as the extension's
    sendForms (extension/background.js) matches a tab; host case and default port do not matter."""
    try:
        return _form_key(a) == _form_key(b)
    except ValueError:
        return a == b


def same_offer(a: str, b: str) -> bool:
    """Whether two URLs are one offer: the same LinkedIn job id, the same JobTeaser offer uuid
    on any subdomain, the same Workday host and requisition id (watch.ats), else the same origin,
    path and query (same_form_url)."""
    li_a, li_b = _linkedin_job_id(a), _linkedin_job_id(b)
    if li_a is not None or li_b is not None:
        return li_a is not None and li_a == li_b
    jt_a, jt_b = _jobteaser_offer(a), _jobteaser_offer(b)
    if jt_a is not None and jt_b is not None:
        return jt_a == jt_b
    wd_a, wd_b = workday_offer(a), workday_offer(b)
    if wd_a is not None and wd_b is not None:
        return wd_a == wd_b
    return same_form_url(a, b)


def offer_at(
    session: Session, user_id: int, url: str, other_than: int | None = None
) -> Offer | None:
    """The user's oldest offer that is the offer at url (same_offer), the exact URL first, or
    None; other_than: an offer id to leave out."""
    mine = [Offer.user_id == user_id, Offer.id != other_than]
    if exact := session.scalar(select(Offer).where(*mine, Offer.url == url).order_by(Offer.id)):
        return exact
    rows = session.execute(select(Offer.id, Offer.url).where(*mine).order_by(Offer.id))
    found = next((offer_id for offer_id, known in rows if same_offer(known, url)), None)
    return session.get(Offer, found) if found is not None else None


def _plain(text: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if not unicodedata.combining(ch)
    ).lower()


def _norm_company(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", _DOT_ABBREV.sub(r"\1", _plain(text)))
    while words and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words)


def company_names(company: str) -> set[str]:
    """The folded names a company goes by: two companies are the same when these meet."""
    names: set[str] = set()
    if outer := _norm_company(_PAREN.sub(" ", company)):
        names.add(outer)
    for inner in _PAREN.findall(company):
        if norm := _norm_company(inner):
            names.add(norm)
        if ":" in inner and (after := _norm_company(inner.rsplit(":", 1)[1])):
            names.add(after)
    return names


def _role_words(role: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]+", _GENDER_MARKER.sub(" ", _plain(role))))


def same_company_and_role(
    row_company: str | None, row_title: str | None, company: str, title: str
) -> bool:
    if not row_company or not row_title:
        return False
    if not (company_names(row_company) & company_names(company)):
        return False
    ra, rb = _role_words(row_title), _role_words(title)
    return bool(ra and rb) and (ra <= rb or rb <= ra)
