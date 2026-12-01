"""Fail when a PR changes runtime files under extension/ without bumping extension/manifest.json.

Compares HEAD against BASE (default origin/main; HEAD^1 in CI). Files ending in `.test.js` or
`.d.ts` are excluded because Chrome never loads them.

Usage: python3 tools/extension_version.py [BASE]   (default origin/main)
"""

import json
import re
import subprocess
import sys
from typing import Any, cast

MANIFEST = "extension/manifest.json"
EXCLUDED_SUFFIXES = (".test.js", ".d.ts")
_VERSION = re.compile(r"\d+(?:\.\d+)*")


def _parse(raw: str | None) -> tuple[int, ...] | None:
    text = (raw or "").strip()
    return tuple(int(p) for p in text.split(".")) if _VERSION.fullmatch(text) else None


def _higher(new: tuple[int, ...], base: tuple[int, ...]) -> bool:
    n = max(len(new), len(base))
    return (*new, *(0,) * (n - len(new))) > (*base, *(0,) * (n - len(base)))


def runtime_changes(base: str) -> list[str]:
    cmd = ["git", "diff", "--name-only", "--no-renames", f"{base}...HEAD"]
    names = subprocess.run(cmd, check=True, capture_output=True, text=True).stdout
    return [
        p
        for p in names.splitlines()
        if p.startswith("extension/") and not p.endswith(EXCLUDED_SUFFIXES)
    ]


def manifest_version(ref: str) -> str | None:
    res = subprocess.run(["git", "show", f"{ref}:{MANIFEST}"], capture_output=True, text=True)
    if res.returncode != 0:
        return None
    data: Any = json.loads(res.stdout)
    raw: Any = cast(dict[str, Any], data).get("version") if isinstance(data, dict) else None
    return raw if isinstance(raw, str) else None


def main(argv: list[str]) -> int:
    base = argv[0] if argv else "origin/main"
    changed = runtime_changes(base)
    if not changed:
        return 0
    base_raw, new_raw = manifest_version(base), manifest_version("HEAD")
    base_ver, new_ver = _parse(base_raw), _parse(new_raw)
    if new_ver is None or (base_ver is not None and not _higher(new_ver, base_ver)):
        print(
            f"Extension changed ({', '.join(changed)}), "
            f"but {MANIFEST} version is {new_raw!r} (base: {base_raw!r})."
        )
        print(f'Raise "version" in {MANIFEST} so Settings warns to reload the extension.')
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
