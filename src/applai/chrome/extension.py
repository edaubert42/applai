"""The applAI extension (ADR 0005), as applAI knows it: its copy, its version, whether it is
connected and its tabs.

The copy is the folder Chrome loads unpacked, kept up to date by applai serve. The version shipped
is the one in extension/manifest.json; the one it last sent is on app.state, and an older one
reloads itself from its copy. It is connected when it asked for its pages within CONNECTED_FOR.
"""

import json
import os
import re
import shutil
from contextlib import suppress
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

from fastapi import Request, Response
from pydantic import BaseModel, ConfigDict, Field

EXTENSION_DIR = Path(__file__).resolve().parents[3] / "extension"
MANIFEST = "manifest.json"
EXTENSION_DIR_VARIABLE = "APPLAI_EXTENSION_DIR"  # the folder Chrome loads the extension from
BROWSER_PREFIX = "/api/browser"  # the routes the extension calls
CONNECTED_FOR = timedelta(minutes=5)  # after the extension's last ask
EXTENSION_HEADER = "X-ApplAI-Extension"
SHIPPED_HEADER = "X-ApplAI-Shipped-Extension"  # the version in extension/manifest.json
_VERSION = re.compile(r"\d+(?:\.\d+)*")


class LockedTab(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    tab_id: int = Field(ge=0)  # Chrome's tab id


def copy_extension(folder: Path, source: Path | None = None) -> str | None:
    """Copy every file of the extension into folder, which must exist; the error, if any.

    Each file is written under a name of its own, then renamed over the old one, so two copies at
    once, or a Chrome reading meanwhile, see each file whole. The manifest goes last: the version
    that makes the extension reload is never there before the files it ships.
    """
    source = source or EXTENSION_DIR
    files = sorted(
        (p for p in source.rglob("*") if p.is_file()),
        key=lambda p: (p.name == MANIFEST, p),
    )
    try:
        if not folder.is_dir():
            raise NotADirectoryError(f"{folder} is not a folder")
        for file in files:
            target = folder / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            _replace(file, target)
    except OSError as error:
        return f"The extension was not copied to {folder}: {error}"
    return None


def _replace(file: Path, target: Path) -> None:
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        shutil.copyfile(file, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def parse_version(raw: str | None) -> tuple[int, ...] | None:
    """Parse a dotted numeric version like '0.3.1' as an int tuple, or None when invalid."""
    text = (raw or "").strip()
    if not _VERSION.fullmatch(text):
        return None
    return tuple(int(part) for part in text.split("."))


def shipped_extension_version(manifest: Path | None = None) -> tuple[int, ...]:
    """The version in extension/manifest.json, parsed for numeric comparison."""
    path = manifest or EXTENSION_DIR / MANIFEST
    data: Any = json.loads(path.read_text(encoding="utf-8"))
    raw: Any = cast(dict[str, Any], data).get("version") if isinstance(data, dict) else None
    parsed = parse_version(raw if isinstance(raw, str) else None)
    if parsed is None:
        raise ValueError(f"Invalid extension version in {path}")
    return parsed


def extension_outdated(version: str | None, manifest: Path | None = None) -> bool:
    """Whether the extension's last version is missing, invalid, or older than shipped."""
    parsed = parse_version(version)
    if parsed is None:
        return True
    shipped = shipped_extension_version(manifest)
    width = max(len(parsed), len(shipped))
    return (*parsed, *(0,) * (width - len(parsed))) < (*shipped, *(0,) * (width - len(shipped)))


def record_extension_version(request: Request, response: Response) -> None:
    """Remember X-ApplAI-Extension on extension routes, never on /api/browser/status, and answer
    with the shipped version: an older extension reloads itself from its folder."""
    if request.url.path != f"{BROWSER_PREFIX}/status":
        request.app.state.extension_version = request.headers.get(EXTENSION_HEADER)
    # A broken manifest is the services' to say, not a failed ask.
    with suppress(OSError, ValueError):
        response.headers[SHIPPED_HEADER] = ".".join(map(str, shipped_extension_version()))


def record_ask(request: Request) -> None:
    """The extension asked for its pages now."""
    request.app.state.extension_asked_at = request.app.state.clock()


def connected(asked: datetime | None, now: datetime) -> bool:
    """Whether the extension asked for its pages, at asked, within CONNECTED_FOR of now."""
    return asked is not None and now - asked <= CONNECTED_FOR


def is_connected(request: Request) -> bool:
    """Whether the extension asked for its pages within CONNECTED_FOR."""
    return connected(request.app.state.extension_asked_at, request.app.state.clock())


def keep_tabs(request: Request, urls: list[str]) -> None:
    """Keep the URLs of the tabs of the extension's group, and when they were posted."""
    request.app.state.tabs_posted = (request.app.state.clock(), urls)


def open_tabs(request: Request) -> list[str] | None:
    """The URLs of the tabs of the extension's group, none when it has not posted them within
    CONNECTED_FOR."""
    posted: tuple[datetime, list[str]] | None = request.app.state.tabs_posted
    if posted is None or request.app.state.clock() - posted[0] > CONNECTED_FOR:
        return None
    return posted[1]
