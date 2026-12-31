"""The candidate's settings, read from settings.yaml in the data directory.

The file is optional, and so is every key in it: a missing one has its default. Settings
are read where they are used, so a change applies without restarting applAI.
"""

import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, cast

import yaml

from applai.profile import DATA_DIR_VARIABLE

SETTINGS_FILE = "settings.yaml"
DEFAULT_REVIEW_MIN_SCORE = 40  # the lowest Triage score the To review screen proposes
DEFAULT_NOTIFICATION_MIN_SCORE = 60  # the lowest one the extension notifies of
DEFAULT_CONTROL_WINDOW, DEFAULT_CONTROL_MIN_LABELS, DEFAULT_CONTROL_MAX_RATE = 20, 20, 10
DEFAULT_FILLING_AGENTS_MAX, DEFAULT_FINAL_VALIDATION_MAX = 2, 5


class SettingsError(Exception):
    """A settings file applAI cannot use. The message never quotes the file."""


def review_min_score(data_dir: Path | str | None = None) -> int:
    """The lowest score of an offer proposed to the candidate, from 0 to 100."""
    value = _read(data_dir).get("review_min_score", DEFAULT_REVIEW_MIN_SCORE)
    if type(value) is not int or not 0 <= value <= 100:
        raise SettingsError(f"{SETTINGS_FILE}: review_min_score must be a whole number, 0 to 100")
    return value


def notification_min_score(data_dir: Path | str | None = None) -> int:
    """The lowest score of an offer the extension notifies the candidate of, from 0 to 100."""
    return _whole(data_dir, "notification_min_score", DEFAULT_NOTIFICATION_MIN_SCORE, 0, 100)


def cv_reword_bullets(data_dir: Path | str | None = None) -> bool:
    """Whether CV tailoring may reword and drop the CV's bullets (« Reformuler et retirer des
    puces du CV »); off by default."""
    value = _read(data_dir).get("cv_reword_bullets", False)
    if type(value) is not bool:
        raise SettingsError(f"{SETTINGS_FILE}: cv_reword_bullets must be true or false")
    return value


def control_window(data_dir: Path | str | None = None) -> int:
    """How many of a level's latest labels its correction rate counts (ADR 0004)."""
    return _whole(data_dir, "control_window", DEFAULT_CONTROL_WINDOW, 1)


def control_min_labels(data_dir: Path | str | None = None) -> int:
    """How many labels a level needs in its window before it can have autonomy."""
    return _whole(data_dir, "control_min_labels", DEFAULT_CONTROL_MIN_LABELS, 1)


def control_max_rate(data_dir: Path | str | None = None) -> int:
    """The highest correction rate, in percent, of a level that has autonomy."""
    return _whole(data_dir, "control_max_rate", DEFAULT_CONTROL_MAX_RATE, 0, 100)


def filling_agents_max(data_dir: Path | str | None = None) -> int:
    """How many filling agents may run at once in Chrome (ADR 0011)."""
    return _whole(data_dir, "filling_agents_max", DEFAULT_FILLING_AGENTS_MAX, 1)


def final_validation_max(data_dir: Path | str | None = None) -> int:
    """How many applications may wait for final validation, filling agents at work included,
    before no filling agent starts (ADR 0011)."""
    return _whole(data_dir, "final_validation_max", DEFAULT_FINAL_VALIDATION_MAX, 1)


def _whole(data_dir: Path | str | None, name: str, default: int, low: int,
           high: int | None = None) -> int:  # fmt: skip
    value = _read(data_dir).get(name, default)
    if type(value) is not int or value < low or (high is not None and value > high):
        bounds = f"{low} or more" if high is None else f"{low} to {high}"
        raise SettingsError(f"{SETTINGS_FILE}: {name} must be a whole number, {bounds}")
    return value


def extension_id(data_dir: Path | str | None = None) -> str | None:
    """The id Chrome gave the applAI extension, whose origin alone may use /api/browser/pages."""
    value = _read(data_dir).get("extension_id")
    if value is not None and not (type(value) is str and re.fullmatch("[a-p]{32}", value)):
        raise SettingsError(f"{SETTINGS_FILE}: extension_id must be the 32 letters Chrome shows")
    return value


def updates_folder(data_dir: Path | str | None = None) -> str | None:
    """The display name of the top-level Outlook folder a mail confirming an application, or a
    sure refusal of one, goes to; None, the default, leaves every mail where it is."""
    settings = _read(data_dir)
    if "acknowledgment_folder" in settings:  # never stop moving without a word
        raise SettingsError(f"{SETTINGS_FILE}: acknowledgment_folder is now called updates_folder")
    value = settings.get("updates_folder")
    if value is not None and not (type(value) is str and value.strip()):
        raise SettingsError(f"{SETTINGS_FILE}: updates_folder must be a folder name")
    return value


@lru_cache(maxsize=8)
def _parse_settings(raw: bytes) -> dict[str, Any]:
    try:
        content = yaml.safe_load(raw)
    except yaml.YAMLError:
        raise SettingsError(f"{SETTINGS_FILE}: not valid YAML") from None
    if content is None:
        return {}
    if not isinstance(content, dict):
        raise SettingsError(f"{SETTINGS_FILE}: must be a mapping of settings")
    return cast(dict[str, Any], content)


def _read(data_dir: Path | str | None) -> dict[str, Any]:
    if data_dir is None:
        data_dir = os.environ.get(DATA_DIR_VARIABLE)
        if not data_dir:
            raise SettingsError(f"{DATA_DIR_VARIABLE} is not set")
    try:
        raw = (Path(data_dir) / SETTINGS_FILE).read_bytes()
    except FileNotFoundError:
        return {}
    except OSError as error:
        raise SettingsError(f"{SETTINGS_FILE}: cannot be read ({error.strerror})") from None
    return _parse_settings(raw)
