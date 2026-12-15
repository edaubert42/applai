"""The copy of extension/ that Chrome loads unpacked, kept up to date by applai serve."""

import os
import shutil
from pathlib import Path
from uuid import uuid4

EXTENSION_DIR = Path(__file__).resolve().parents[3] / "extension"
MANIFEST = "manifest.json"
EXTENSION_DIR_VARIABLE = "APPLAI_EXTENSION_DIR"  # the folder Chrome loads the extension from


def copy_extension(folder: Path, source: Path = EXTENSION_DIR) -> str | None:
    """Copy every file of the extension into folder, which must exist; the error, if any.

    Each file is written under a name of its own, then renamed over the old one, so two copies at
    once, or a Chrome reading meanwhile, see each file whole. The manifest goes last: the version
    that makes the extension reload is never there before the files it ships.
    """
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
