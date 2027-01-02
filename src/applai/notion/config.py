"""notion.yaml, in the data directory: the Notion database applAI reads and writes.

    database_id: <the Notion database's id>
    properties:          # the names of the database's properties
      url: <a url, title or rich text property>
      title: <...>
      company: <...>
      status: <a status or select property>
      sent_date: <a date property>  # optional
      cover_letter: <a checkbox property>  # optional: checked when a letter went with the form
    sent_status: Candidature envoyée  # optional
    refused_status: Refus  # optional: a refused application's, never overwritten by sent_status
    interview_status: Entretien  # optional, no default: without it an interview writes nothing
    exchange_status: Échange avec la société  # optional, no default: the same for an exchange
    keep_statuses: [Refusée, Entretien]  # optional: statuses never overwritten by sent_status
    archived_statuses: [Abandonnée]  # optional: the scan reads no offer with one of these, and an
                                    # archived application's row takes the first

Errors name the file or the property, never a value (ADR 0001).
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from applai.notion.client import NotionError
from applai.profile import DATA_DIR_VARIABLE

CONFIG_FILE = "notion.yaml"
SENT_STATUS = "Candidature envoyée"
REFUSED_STATUS = "Refus"


class _Config(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Properties(_Config):
    url: str
    title: str
    company: str
    status: str
    sent_date: Annotated[str, Field(min_length=1)] | None = None
    cover_letter: Annotated[str, Field(min_length=1)] | None = None


class NotionConfig(_Config):
    # Hex digits and dashes only: the id goes into the query's URL path.
    database_id: Annotated[str, Field(pattern=r"^[0-9a-fA-F-]{32,36}$")]
    properties: Properties
    sent_status: Annotated[str, Field(min_length=1)] = SENT_STATUS
    refused_status: Annotated[str, Field(min_length=1)] = REFUSED_STATUS
    interview_status: Annotated[str, Field(min_length=1)] | None = None
    exchange_status: Annotated[str, Field(min_length=1)] | None = None
    keep_statuses: tuple[Annotated[str, Field(min_length=1)], ...] = ()
    archived_statuses: tuple[Annotated[str, Field(min_length=1)], ...] = ()

    @property
    def fact_statuses(self) -> tuple[str, ...]:
        """The statuses of an interview and an exchange, those configured."""
        return tuple(s for s in (self.interview_status, self.exchange_status) if s)

    @property
    def archived_status(self) -> str | None:
        """The status an archived application's row takes, none when none is configured."""
        return next(iter(self.archived_statuses), None)

    def status_of(self, standing: tuple[str, ...]) -> str:
        """The status of the first key of standing() that has one; sent_status always does."""
        return next(status for key in standing if (status := getattr(self, key)))


@lru_cache(maxsize=8)
def _parse_config(path: Path, raw: bytes) -> NotionConfig:
    try:
        content = yaml.safe_load(raw)
    except yaml.YAMLError:
        raise NotionError(f"{path}: not valid YAML") from None
    try:
        return NotionConfig.model_validate(content)
    except ValidationError as error:
        problems = [
            f"{'.'.join(str(part) for part in detail['loc']) or 'the file'}: {detail['msg']}"
            for detail in error.errors()
        ]
    # Outside the except clause, so the ValidationError, which quotes values, is not chained.
    raise NotionError("\n  ".join([f"{path}: refused", *problems]))


def load_config(data_dir: Path | str | None = None) -> NotionConfig:
    """Read notion.yaml in data_dir, by default the directory APPLAI_DATA_DIR names."""
    if data_dir is None:
        data_dir = os.environ.get(DATA_DIR_VARIABLE) or _missing_data_dir()
    path = Path(data_dir) / CONFIG_FILE
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise NotionError(f"{path}: cannot be read ({error.strerror})") from None
    return _parse_config(path, raw)


def _missing_data_dir() -> str:
    raise NotionError(
        f"{DATA_DIR_VARIABLE} is not set: set it to the candidate's data directory,"
        " or pass that directory to sync_notion()."
    )
