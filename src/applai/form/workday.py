"""The rows the candidate picks on every Workday form, kept once in workday.yaml in the data
directory, exactly as Workday writes them: each school with its degree, field of study and
years; each language, whether fluent, its overall level and its levels by rank (1-5); each
certification with the months it was issued and expires; the skills; and the first step's
choices (how they heard of the offer, the phone's device type and country code). Its first
school also fills a one-page form's flat education block, on any site.

Each tenant words its options its own way (#1128): a degree, a field of study, a
certification's name, a skill and how they heard take one label or a list. Code picks the
first label the field's options hold (site_rows); with none, it asks the first, the others its
alternatives, which the extension searches in order on a search list. A level field gets the
one option naming its rank (rank_option). A row no option holds is never replaced by a near
one: it is reported option_missing.

On a Workday form, code plans them (applai.form.filling). Without the file nothing changes; a
file applAI cannot read stops the plan, its message naming the file, never a value (ADR 0001).
"""

import re
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from applai.profile import Profile, load_data_file
from applai.text import fold
from applai.texts.cv_tailoring import chosen_source
from applai.texts.flat_blocks import flat_blocks
from applai.texts.pdf.cv_source import source_dump

WORKDAY_FILE = "workday.yaml"
MONTH = r"^(0[1-9]|1[0-2])/[0-9]{4}$"  # the MM/YYYY the form_filler types
DEVICE = re.compile(r"\b(device type|type d appareil)\b")  # a folded label
_MOBILE = re.compile(r"\b(mobile|portable|cell(ular)?)\b")  # a folded option naming a mobile phone
CHOICES = ("select", "radio", "checkbox")  # the field types that pick among options
HINT = re.compile(r"\([^)]*\)|\[[^]]*\]")  # a hint in brackets after a label


class _Rows(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")  # a typo is refused, not ignored


type Labels = str | Annotated[tuple[str, ...], Field(min_length=1)]  # one label, or in order
type Rank = Annotated[int, Field(ge=1, le=5)]  # a language level, 1 (basic) to 5 (native)
type Alternatives = list[list[str]] | None  # each row's other labels, aligned with its value


class School(_Rows):
    school: str
    degree: Labels | None = None
    field_of_study: Labels | None = None
    start: int | None = Field(default=None, alias="from")  # years
    end: int | None = Field(default=None, alias="to")
    level: int | None = None  # RNCP level of the degree (7: Bac+5), for a form's level select
    comment: str | None = None  # a form's free comment on the studies, never invented


class Levels(_Rows):
    reading: Rank | None = None
    speaking: Rank | None = None
    writing: Rank | None = None
    comprehension: Rank | None = None
    overall: Rank | None = None


class Language(_Rows):
    language: str
    fluent: bool = False
    overall: str | Rank | None = None  # a row as written, or a rank: levels.overall's short form
    levels: Levels = Levels()


class Certification(_Rows):
    name: Labels
    issued: str | None = Field(default=None, pattern=MONTH)  # MM/YYYY, as the form takes it
    expires: str | None = Field(default=None, pattern=MONTH)


class MyInformation(_Rows):
    how_did_you_hear: Labels | None = None
    phone_device_type: str | None = None
    phone_country_code: str | None = None


class WorkdayRows(_Rows):
    education: tuple[School, ...] = ()
    languages: tuple[Language, ...] = ()
    certifications: tuple[Certification, ...] = ()
    skills: tuple[Labels, ...] = ()
    my_information: MyInformation = MyInformation()


def workday_rows(data_dir: Path) -> WorkdayRows | None:
    """The candidate's Workday rows; None without workday.yaml. A ProfileError for a file
    applAI cannot read."""
    path = data_dir / WORKDAY_FILE
    if not path.exists():
        return None
    return load_data_file(path, WorkdayRows, "Workday rows")


# The folded Workday labels of the fields workday.yaml fills, without a hint in brackets.
_SCHOOL = re.compile(r"\b(school|university|ecole|universite|etablissement)\b")
_DEGREE = re.compile(r"\b(degree|diplome)\b")
_STUDY = re.compile(r"\b(field of study|domaine d etudes?|discipline)\b")
_FROM = re.compile(r"^(from|de|du|debut)$")
_TO = re.compile(r"^(to|a|au|jusqu a|fin)$")
_LANGUAGE = re.compile(r"^(language|langue)$")
_FLUENT = re.compile(r"\b(fluent|couramment)\b")
_OVERALL = re.compile(r"\b(overall|global|globale)\b")
_CERTIFICATION = re.compile(r"^(certification|certificate|certificat)$")
_ISSUED = re.compile(r"\b(issued|delivr\w*|obtention)\b")
_EXPIRES = re.compile(r"\bexpir\w*\b")
_LEVELS = (  # a language's level fields, by Levels' names; « Compréhension écrite » is one
    ("comprehension", re.compile(r"\b(comprehension|listening)\b")),
    ("reading", re.compile(r"\b(reading|lecture)\b")),
    ("writing", re.compile(r"\b(writing|ecriture|redaction|expression ecrite)\b")),
    ("speaking", re.compile(r"\b(speaking|expression orale)\b")),
)
_RANKS = (  # the words of a folded option naming each rank, 1 to 5
    re.compile(r"\b(basic|basique|beginner|debutant)\b"),
    re.compile(r"\b(intermediate|intermediaire)\b"),
    re.compile(r"\b(advanced|avance)\b"),
    re.compile(r"\b(fluent|courant)\b"),
    re.compile(r"\b(native|natif|maternelle)\b"),
)
_DIGIT = re.compile(r"^\s*([1-5])(?![0-9])")  # « 3-Intermédiaire »

# A label's pattern, its value: labels, a rank on a level field, True to tick a box.
type Values = list[tuple[re.Pattern[str], Labels | int | bool | None]]


type Planned = tuple[Literal["fill", "choose"], str | list[str], Alternatives]


def site_rows(rows: list[Labels], options: list[str]) -> tuple[list[str], Alternatives]:
    """The rows to pick, one per row of workday.yaml: its first label the options hold; with
    none (a search list, whose options are not read, or a site lacking it), its first, its
    others its alternatives in order, which the extension searches (none: no alternatives)."""
    value, alternatives = list[str](), list[list[str]]()
    for row in rows:
        tried = [row] if isinstance(row, str) else list(row)
        held = next((label for label in tried if label in options), None)
        value.append(held or tried[0])
        alternatives.append([] if held else tried[1:])
    return value, alternatives if any(alternatives) else None


def _rank(option: str) -> int | None:
    """The rank an option names: its leading digit, else the one rank its words name."""
    if digit := _DIGIT.match(option):
        return int(digit.group(1))
    named = [n for n, words in enumerate(_RANKS, 1) if words.search(fold(option))]
    return named[0] if len(named) == 1 else None


def rank_option(rank: int, options: list[str]) -> str:
    """The one option naming rank; with several or none, "<rank>/5", which no option holds:
    the extension reports it option_missing, never one of several."""
    named = [option for option in options if _rank(option) == rank]
    return named[0] if len(named) == 1 else f"{rank}/5"


def workday_label(field: dict[str, Any]) -> str:
    return fold(HINT.sub(" ", field["label"]))


def block_plan(block: list[dict[str, Any]], values: Values) -> dict[int, Planned]:
    """What each field of a block gets: the value of the first pattern its label matches, a row
    to pick on a choice field (site_rows), the option naming a rank (rank_option), a text to
    type on a text or month field (its first label); True ticks a box."""
    planned: dict[int, Planned] = {}
    for k, field in enumerate(block):
        label, kind = workday_label(field), field["type"]
        value = next((value for pattern, value in values if pattern.search(label)), None)
        if value is True and kind == "checkbox" and not field["options"]:
            planned[k] = ("choose", [field["label"]], None)
        elif type(value) is int and kind in CHOICES:
            planned[k] = ("choose", [rank_option(value, field["options"])], None)
        elif isinstance(value, str | tuple) and kind in CHOICES:
            planned[k] = ("choose", *site_rows([value], field["options"]))
        elif isinstance(value, str | tuple) and kind in ("text", "month", "textarea"):
            planned[k] = ("fill", value if isinstance(value, str) else value[0], None)
    return planned


def section_values(labels: list[str], rows: WorkdayRows) -> list[Values]:
    """For an add-another section known by its first block's folded labels (schools, languages
    or certifications), one list of values per row of workday.yaml, each with the pattern of the
    labels that get it. None for another section, and none when the file has no row for it: the
    CV plan keeps the section."""
    if any(_SCHOOL.search(label) for label in labels):
        return [
            [
                (_SCHOOL, s.school),
                (_DEGREE, s.degree),
                (_STUDY, s.field_of_study),
                (_FROM, None if s.start is None else str(s.start)),
                (_TO, None if s.end is None else str(s.end)),
            ]
            for s in rows.education
        ]
    if any(_LANGUAGE.search(label) for label in labels):
        return [
            [
                (_FLUENT, lang.fluent or None),
                (_LANGUAGE, lang.language),
                *[(pattern, getattr(lang.levels, name)) for name, pattern in _LEVELS],
                (_OVERALL, lang.levels.overall or lang.overall),
            ]
            for lang in rows.languages
        ]
    if any(_CERTIFICATION.search(label) for label in labels):
        return [
            [(_CERTIFICATION, c.name), (_ISSUED, c.issued), (_EXPIRES, c.expires)]
            for c in rows.certifications
        ]
    return []


# A one-page form's experience and education fields, read flat: its labels start with the
# block's name, section or not (« Expérience : Métier / fonction »); the patterns match folded
# labels, the first one a label matches giving its value.
_LEVEL_7 = re.compile(r"\b(bac ?5|master|niveau 7|rncp 7|m2)\b")  # a folded option: fold drops "+"
LEVEL_7 = "Bac+5"  # asked as written when no option is level 7: the form reports it missing
_PLACE = re.compile(r"\b(lieu|ville|place|city|location)\b")
_BEGIN = re.compile(r"\b(debut|start|from)\b")
_FINISH = re.compile(r"\b(fin|end|to)\b")
_JOB = re.compile(r"\b(metier|fonction|poste|intitule|job title|title|position|role)\b")
_COMPANY = re.compile(r"\b(entreprise|societe|employeur|company|employer)\b")
_MISSIONS = re.compile(r"\b(missions?|description|responsabilites)\b")
_LEVEL = re.compile(r"\b(niveau|level)\b")
_SPECIALITY = re.compile(r"\b(specialite|filiere|field of study|domaine|discipline)\b")
_COMMENT = re.compile(r"\b(commentaires?|comments?)\b")
_CURRENT = re.compile(r"\b(present|aujourd hui|now|current)$")  # folded: a job still held
_DATES = re.compile(r"\s+[-\u2013\u2014]\s+")  # the dash between a CV entry's two dates


def level_option(options: list[str]) -> str:
    """The one option naming level 7 (Bac+5); else LEVEL_7, which no option holds: never a
    lower level, never one of several."""
    named = [option for option in options if _LEVEL_7.search(fold(option))]
    return named[0] if len(named) == 1 else LEVEL_7


def education_values(school: School) -> Values:
    """What a flat education block's labels get from a school of workday.yaml, the place and the
    unknown ones nothing. The level is LEVEL_7 for RNCP level 7, the one known."""
    return [
        (_PLACE, None),
        (_LEVEL, LEVEL_7 if school.level == 7 else None),
        (_DEGREE, school.degree),
        (_SPECIALITY, school.field_of_study),
        (_COMMENT, school.comment),
        (_BEGIN, None if school.start is None else str(school.start)),
        (_FINISH, None if school.end is None else str(school.end)),
        (_SCHOOL, school.school),
    ]


def experience_values(entry: dict[str, Any]) -> Values:
    """What a flat experience block's labels get from a CV source's entry: its title, its
    « Company, City » split, its dates as written, its bullets one per line."""
    company, comma, city = entry["company"].rpartition(", ")
    begin, *rest = _DATES.split(entry["dates"], maxsplit=1)
    finish = rest[0] if rest and not _CURRENT.search(fold(rest[0])) else None
    return [
        (_PLACE, city if comma else None),
        (_JOB, entry["title"]),
        (_COMPANY, company if comma else city),
        (_BEGIN, begin.strip()),
        (_FINISH, finish and finish.strip()),
        (_MISSIONS, "\n".join(entry["bullets"]) or None),
    ]


def site_device_type(label: str, chosen: list[str], options: list[str]) -> list[str]:
    """The rows to pick on a field. On the phone device type, when the stored mobile row is not
    among the options, the one option of the site that names a mobile phone; else the stored
    rows, which the form_filler reports missing."""
    if not DEVICE.search(label) or chosen[0] in options or not _MOBILE.search(fold(chosen[0])):
        return chosen
    named = [option for option in options if _MOBILE.search(fold(option))]
    return named if len(named) == 1 else chosen


type Entries = dict[str, dict[str, Any]]  # a CV source's entries, by their path


def cv_entries(data: dict[str, Any]) -> Entries:
    """The CV source's experiences, one per role, then its education entries, by path."""
    entries: Entries = {}
    for i, job in enumerate(data["experience"]):
        for j, role in enumerate(job["roles"] or [job]):
            path = f"experience[{i}].roles[{j}]" if job["roles"] else f"experience[{i}]"
            entries[path] = {
                "title": role["title"],
                "company": job["company"],
                "dates": role["dates"],
                "bullets": role["bullets"],
            }
    for i, school in enumerate(data["education"]):
        entries[f"education[{i}]"] = {
            key: school[key] for key in ("school", "degree", "note", "dates")
        }
    return entries


def flat_plan(
    fields: list[dict[str, Any]],
    data_dir: Path,
    profile: Profile,
    offer: tuple[str, str | None, str | None],
    language: str | None,
    rows: WorkdayRows | None,
) -> dict[int, Planned]:
    """What each field of the flat blocks gets, by its index in the form. Raises CvError for a
    CV source that fails its checks."""
    blocks = flat_blocks(fields)
    entries: Entries = {}
    if profile.cv_sources and any(b.kind == "experience" for b in blocks):
        source = chosen_source(data_dir, profile, *offer, language)[1]
        entries = cv_entries(source_dump(data_dir, source))
    job = next((e for path, e in entries.items() if path.startswith("experience")), None)
    school = rows.education[0] if rows and rows.education else None
    planned: dict[int, Planned] = {}
    for block in blocks:
        if block.kind == "experience":
            values = experience_values(job) if job else []
        else:
            values = education_values(school) if school else []
        for k, (kind, value, alternatives) in block_plan(
            fields[block.start : block.start + block.size], values
        ).items():
            field = fields[block.start + k]
            if field["type"] == "month" and not re.fullmatch(MONTH, str(value)):
                continue  # a month the CV does not give: left to the candidate
            if value == [LEVEL_7]:
                value = [level_option(field["options"])]
            planned[block.start + k] = (kind, value, alternatives)
    return planned
