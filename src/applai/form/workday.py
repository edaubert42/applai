"""The rows the candidate picks on every Workday form, kept once in workday.yaml in the data
directory, exactly as Workday writes them: each school with its degree, field of study and
years; each language, whether fluent, and its overall level; each certification with the months
it was issued and expires; the skills; and the first step's choices (how they heard of the
offer, the phone's device type and country code).

On a Workday form, code plans them (applai.form.filling): the form_filler picks that row or
reports it missing, never a near one. Without the file nothing changes; a file applAI cannot
read stops the plan, its message naming the file, never a value (ADR 0001).
"""

import re
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from applai.profile import load_data_file
from applai.text import fold

WORKDAY_FILE = "workday.yaml"
MONTH = r"^(0[1-9]|1[0-2])/[0-9]{4}$"  # the MM/YYYY the form_filler types
DEVICE = re.compile(r"\b(device type|type d appareil)\b")  # a folded label
_MOBILE = re.compile(r"\b(mobile|portable|cell)\b")  # a folded option naming a mobile phone


class _Rows(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")  # a typo is refused, not ignored


class School(_Rows):
    school: str
    degree: str | None = None
    field_of_study: str | None = None
    start: int | None = Field(default=None, alias="from")  # years
    end: int | None = Field(default=None, alias="to")


class Language(_Rows):
    language: str
    fluent: bool = False
    overall: str | None = None


class Certification(_Rows):
    name: str
    issued: str | None = Field(default=None, pattern=MONTH)  # MM/YYYY, as the form takes it
    expires: str | None = Field(default=None, pattern=MONTH)


class MyInformation(_Rows):
    how_did_you_hear: str | None = None
    phone_device_type: str | None = None
    phone_country_code: str | None = None


class WorkdayRows(_Rows):
    education: tuple[School, ...] = ()
    languages: tuple[Language, ...] = ()
    certifications: tuple[Certification, ...] = ()
    skills: tuple[str, ...] = ()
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

type Values = list[tuple[re.Pattern[str], str | bool | None]]  # a label's pattern, its value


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
            [(_FLUENT, lang.fluent or None), (_LANGUAGE, lang.language), (_OVERALL, lang.overall)]
            for lang in rows.languages
        ]
    if any(_CERTIFICATION.search(label) for label in labels):
        return [
            [(_CERTIFICATION, c.name), (_ISSUED, c.issued), (_EXPIRES, c.expires)]
            for c in rows.certifications
        ]
    return []


def site_device_type(label: str, chosen: list[str], options: list[str]) -> list[str]:
    """The rows to pick on a field. On the phone device type, when the stored mobile row is not
    among the options, the one option of the site that names a mobile phone; else the stored
    rows, which the form_filler reports missing."""
    if not DEVICE.search(label) or chosen[0] in options or not _MOBILE.search(fold(chosen[0])):
        return chosen
    named = [option for option in options if _MOBILE.search(fold(option))]
    return named if len(named) == 1 else chosen
