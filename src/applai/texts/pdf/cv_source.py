"""The candidate's CV source, cv/cv_{lang}.yaml in the data directory: read, refused, tailored.

The source is refused as a whole when a required key is missing: the error names the key,
never its value, which may be the real candidate's data (ADR 0001). A tailoring's changes are
applied to a copy, only where the source still has the old text. One function reads it all:
cv_source(path, contract, changes). The others (source_headlines, source_dump, contract_intro,
listed, bullet) are what callers read from it.
"""

import copy
import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal, Self, cast

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pydantic_core import ErrorDetails


class CvError(Exception):
    """A CV that cannot be rendered. The message never holds a value from the source."""


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Contact(_Section):
    city: str
    email: str
    phone: str


class Links(_Section):
    linkedin: Annotated[str, Field(pattern=r"^https?://")] | None = None
    github: Annotated[str, Field(pattern=r"^https?://")] | None = None


class Titles(_Section):
    skills: str
    experience: str
    projects: str
    education: str
    langcert: str


class Labeled(_Section):
    label: str
    text: str


class Role(_Section):
    title: str
    dates: str
    bullets: tuple[str, ...]


class Experience(_Section):
    title: str | None = None
    company: str  # "Company, City"
    dates: str
    bullets: tuple[str, ...] | None = None
    intro: str | None = None
    roles: tuple[Role, ...] | None = None

    @model_validator(mode="after")
    def _bullets_or_intro_and_roles(self) -> Self:
        if self.roles is not None and self.intro is not None and self.bullets is None:
            return self
        if self.bullets is not None and self.title is not None and self.roles is None:
            return self
        raise ValueError("needs title and bullets, or intro and roles")


class Project(_Section):
    name: str
    desc: str
    tech: str
    bullets: tuple[str, ...] = ()


class Education(_Section):
    school: str  # "School, City"
    degree: str
    note: str | None = None
    dates: str


class CvSource(_Section):
    name: str
    contact: Contact
    links: Links = Links()
    headlines: Mapping[str, str]
    summary: str
    summaries: Mapping[str, str] = {}
    titles: Titles
    skills: tuple[Labeled, ...]
    langcert: tuple[Labeled, ...]
    experience: tuple[Experience, ...]
    projects: tuple[Project, ...]
    education: tuple[Education, ...]
    interests: Labeled | None = None  # one more line of langcert


@dataclass(frozen=True)
class Change:
    """A change to a copy of a source: reorder a list, reword or drop one of its bullets, or
    replace the contract's intro (path "summary").

    old is the bullet's text or the intro, or a reorder's items as a JSON list; new is the new
    text, or the items in their new order; none for a drop. Applied only where the source still
    has old.
    """

    op: Literal["reorder", "reword", "drop", "intro"]
    path: str  # skills, experience[0].bullets, experience[1].roles[0].bullets[2], summary…
    old: str
    new: str | None


def cv_source(path: Path, contract: str, changes: Sequence[Change] = ()) -> CvSource:
    """The source at path with the changes applied to a copy of it.

    CvError when the source is refused, has no headline for contract, or no longer has the old
    text of a change.
    """
    source = _load_source(path)
    if contract not in source.headlines:
        raise CvError(f"{path}: headlines.{contract}: no headline")
    return _changed(source, contract, changes) if changes else source


def stale_changes(path: Path, contract: str, changes: Sequence[Change]) -> list[int]:
    """The places in changes of those whose old text the source at path no longer has.

    CvError when the source itself is refused: that says nothing of a change.
    """
    source, stale = cv_source(path, contract), list[int]()
    for i, change in enumerate(changes):
        try:
            _changed(source, contract, [change])
        except CvError:
            stale.append(i)
    return stale


def _changed(source: CvSource, contract: str, changes: Sequence[Change]) -> CvSource:
    bullets = [change for change in changes if change.op != "intro"]
    data = _apply_changes(source.model_dump(mode="json"), bullets)
    for intro in (change for change in changes if change.op == "intro"):
        if contract_intro(data, contract) != intro.old:
            raise CvError(f"{intro.path}: the CV source changed since it was tailored")
        data["summaries"] = {**data["summaries"], contract: intro.new}
    return CvSource.model_validate(data)


def source_headlines(data_dir: Path | str, source: Path | str) -> list[str]:
    """The contracts the CV source (a path inside data_dir) has a headline for."""
    return list(_load_source(Path(data_dir) / source).headlines)


def source_dump(data_dir: Path | str, source: Path | str) -> dict[str, Any]:
    """The CV source (a path inside data_dir) as plain data, where change paths point."""
    return _load_source(Path(data_dir) / source).model_dump(mode="json")


def contract_intro(data: Mapping[str, Any], contract: str) -> str:
    """The intro a CV source (as plain data) has for contract: its summaries', else its summary."""
    return data["summaries"].get(contract, data["summary"])


_PATH = re.compile(r"[a-z]+(\[\d+\])*(\.[a-z]+(\[\d+\])*)*")


def _parts(path: str) -> list[str | int]:
    if not _PATH.fullmatch(path):
        raise CvError(f"{path}: not a path")
    return [int(i) if i else key for key, i in re.findall(r"([a-z]+)|\[(\d+)\]", path)]


def _at(data: Any, parts: Sequence[str | int]) -> Any:
    for part in parts:
        if isinstance(part, int) and isinstance(data, list) and part < len(cast(list[Any], data)):
            data = cast(list[Any], data)[part]
        elif isinstance(part, str) and isinstance(data, dict) and part in data:
            data = cast(dict[str, Any], data)[part]
        else:
            return None
    return data


def listed(data: dict[str, Any], path: str) -> list[str] | None:
    """The texts of the list a reorder may name: a list of bullets, or skills (its lines)."""
    parts = _parts(path)
    found = _at(data, parts)
    if path == "skills" and isinstance(found, list):
        return [f"{skill['label']}: {skill['text']}" for skill in cast(list[dict[str, str]], found)]
    if parts[-1] == "bullets" and isinstance(found, list):
        return list(cast(list[str], found))
    return None


def bullet(data: dict[str, Any], path: str) -> str | None:
    """The bullet a reword or a drop may name, or None."""
    parts = _parts(path)
    found = _at(data, parts)
    return found if parts[-2:-1] == ["bullets"] and isinstance(found, str) else None


def _apply_changes(data: dict[str, Any], changes: Sequence[Change]) -> dict[str, Any]:
    """A copy of the source's data with the changes; CvError where it no longer has their old."""
    edits: dict[str, dict[int, str | None]] = {}
    orders: dict[str, list[str]] = {}
    for change in changes:
        if change.op == "reorder":
            if listed(data, change.path) != json.loads(change.old):
                raise CvError(f"{change.path}: the CV source changed since it was tailored")
            orders[change.path] = json.loads(change.new or "[]")
        else:
            if bullet(data, change.path) != change.old:
                raise CvError(f"{change.path}: the CV source changed since it was tailored")
            list_path, _, index = change.path.rpartition("[")
            edits.setdefault(list_path, {})[int(index[:-1])] = change.new
    data = copy.deepcopy(data)
    for path in edits.keys() | orders.keys():
        parts = _parts(path)
        items: list[Any] = _at(data, parts)
        texts, new_order = listed(data, path) or [], orders.get(path)
        order = range(len(items)) if new_order is None else [texts.index(t) for t in new_order]
        changed = edits.get(path, {})
        kept = [changed.get(i, items[i]) for i in order]
        _at(data, parts[:-1])[parts[-1]] = [item for item in kept if item is not None]
    return data


def _load_source(path: Path) -> CvSource:
    try:
        content: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise CvError(f"{path}: cannot be read ({error.strerror})") from None
    except yaml.YAMLError:
        raise CvError(f"{path}: not valid YAML") from None  # PyYAML's message can quote it
    try:
        return CvSource.model_validate(content)
    except ValidationError as error:
        problems = [_describe(detail) for detail in error.errors()]
    raise CvError("\n  ".join([f"{path}: CV refused", *problems]))


def _describe(detail: ErrorDetails) -> str:
    """Where a problem is and what it is, without any value taken from the file."""
    loc = detail["loc"]
    if detail["type"] == "extra_forbidden":
        loc = (*loc[:-1], "<unknown field>")  # the name comes from the file too
    key = ""
    for part in loc:
        key += f"[{part}]" if isinstance(part, int) else f".{part}" if key else part
    return f"{key}: {detail['msg']}" if key else detail["msg"]
