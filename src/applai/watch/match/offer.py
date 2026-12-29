"""Whether two offers or two companies are one, whatever the site or the database they come from.

Two offers are one when they share a LinkedIn job id, a JobTeaser offer uuid (on any subdomain)
or a Workday requisition (watch.ats), else the same origin, path and query (same_form_url).
Two companies are one when their folded names meet: accents, case, dots in abbreviations and
legal suffixes (SAS, Inc, ...) do not matter, and a client in parentheses ("Agency (client:
Acme)") is a name of the company too.
"""

import re
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.headline import CONTRACT_WORD
from applai.models import Offer
from applai.watch.ats import ats_offer, workday_offer
from applai.watch.details import on_jobteaser, on_linkedin

_LINKEDIN_JOB = re.compile(r"^/(?:comm/)?jobs/view/(?:[^/]+-)?(\d+)/?$")
_JOBTEASER_OFFER = re.compile(
    r"/job-offers/([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.IGNORECASE
)
_LEGAL_SUFFIXES = frozenset({"sas", "sa", "sarl", "inc", "ltd", "gmbh"})
_PAREN = re.compile(r"\(([^)]*)\)")
_DOT_ABBREV = re.compile(r"\b([a-z])\.(?=[a-z]\b)")
_GENDER_MARKER = re.compile(r"\b(?:h|f|m)(?:\s*[/\-]\s*(?:h|f|m|x)){1,2}\b")


def linkedin_job_id(url: str) -> str | None:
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
    li_a, li_b = linkedin_job_id(a), linkedin_job_id(b)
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


# The query parameters that only say where the visitor comes from, beside utm_*, lower case.
_SOURCE_PARAMS = frozenset({"src", "source", "idorigine", "trk", "gh_src", "lever-source"})
# The names a job's query parameter goes by, letters only; a ref may be the visitor's site.
_REFS = frozenset({"ref", "reference"})
_JOB_NOUNS = ("job", "offre", "offer", "req", "requisition", "vacancy", "poste", "annonce")
_JOB_PARAMS = {name for noun in _JOB_NOUNS for name in (noun, f"{noun}id", f"id{noun}")} | {
    "id",
    "jid",
    "ghjid",
    *_REFS,
}
_JOB_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
# A number that is neither a year nor short (a step, a department), or an ATS's code: R0012345.
_JOB_NUMBER = re.compile(r"(?!(?:19|20)\d\d$)\d{3,}|[a-z]{1,4}\d{5,}")
_SHORT_ID = re.compile(r"(?!(?:19|20)\d\d$)\d+")  # a whole parameter's value
_COMPANY_PART = re.compile(  # what follows names the company, whatever number it holds
    r"/(?:compan(?:y|ies)|entreprises?|societes?|clients?|agenc(?:y|ies|es?)|groupes?)/[^/]+"
)


def _words(*texts: str | None) -> set[str]:
    return {word for text in texts for word in re.findall(r"[a-z0-9]+", _plain(text or ""))}


_COMMON_WORDS = _words(
    "les des une pour avec dans sur aux par the and for with all tous toutes offre offres offer"
    " emploi emplois poste postes job jobs apply career careers recrutement candidature"
    " application spontanee spontaneous mois months temps time"
)


def _job_page(url: str) -> tuple[object, ...] | None:
    """What tells a form's page: its host, path and query, the parameters naming the visitor's
    source left out, an ATS offer's /apply too, and the route a fragment holds; None for a URL that
    is not a web page's."""
    try:
        parts = urlsplit(url)
        address = ats_offer(url.replace("/apply/applyManually", "/apply"))
        page = urlsplit(address[0]) if address else parts._replace(scheme="https")
        key = _form_key(page.geturl())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return None
    query = parse_qsl(parts.query, keep_blank_values=True)
    kept = [(n, v) for n, v in query if n.lower() not in _SOURCE_PARAMS and n[:4].lower() != "utm_"]
    route = parts.fragment if re.search(r"[/=]", parts.fragment) else ""  # #/job/12, not #postuler
    return (*key[1:4], *sorted(kept), route)


def _names_a_job(url: str, offers: tuple[Offer, Offer]) -> bool:
    """Whether url names one job, not a page a site shares between several (/apply): an ATS offer's
    address, an identifier in its path or in a job's parameter, or one part of its path or that
    parameter with two words of both offers' titles. Company, contract and place words or numbers
    name none; unsure, it does not."""
    if ats_offer(url.replace("/apply/applyManually", "/apply")):
        return True
    parts = urlsplit(url)
    path = _COMPANY_PART.sub("", _plain(unquote(parts.path)))
    others = _COMMON_WORDS | _words(*(t for o in offers for t in (o.company, o.location)))
    if _JOB_UUID.search(path) or any(map(_JOB_NUMBER.fullmatch, _words(path) - others)):
        return True
    a, b = (_words(CONTRACT_WORD.sub(" ", _plain(offer.title))) - others for offer in offers)
    title = {word for word in a & b if len(word) > 2}  # not de, en, h, f
    if any(len(title & _words(part)) > 1 for part in path.split("/")):
        return True
    for name, value in parse_qsl(parts.query):
        name, words = re.sub(r"[^a-z]", "", name.lower()), _words(value) - others
        # the number of the company (Northwind 360), the place or the title (24 h) is no job's id
        in_title = len(value) < 4 and value in _words(*(offer.title for offer in offers))
        if name not in _JOB_PARAMS or value in others or in_title:
            continue
        if _JOB_UUID.search(value.lower()) or any(map(_JOB_NUMBER.fullmatch, words)):
            return True
        # a ref may be the visitor's site; else a short id (job=12) or the title, never one word
        if name not in _REFS and (_SHORT_ID.fullmatch(value) or len(title & words) > 1):
            return True
    return False


def same_job_form(a: str, b: str, offers: tuple[Offer, Offer]) -> bool:
    """Whether two URLs are the form of one job, that of both offers: the same page but for the
    parameters naming the visitor's source, and a page that names a job."""
    page = _job_page(a)
    return page is not None and page == _job_page(b) and _names_a_job(a, offers)
