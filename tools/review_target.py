"""Fetch an issue's ## Target image and a PR's After screenshot for the reviewer agent (#378).

Stdlib-only so agent-reviewer.yml runs it without `uv sync`. Prints `none` when the PR closes
no issue, the issue has no `## Target` image, or the PR changes nothing under frontend/ or
extension/ and no screenshots run starts; a PR that does waits for its run until the timeout.
Else writes `target.png` and `after.png` into OUT_DIR and prints `ready`.

Usage: python3 tools/review_target.py PR HEAD_SHA OUT_DIR
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from questions import BOT, comments

Run = Callable[..., subprocess.CompletedProcess[str]]
MARKER, MAX_BYTES = "<!-- applai-screenshots -->", 20 * 1024 * 1024
ALLOWED_HOSTS = frozenset(
    {
        "raw.githubusercontent.com",
        "github.com",
        "user-images.githubusercontent.com",
        "private-user-images.githubusercontent.com",
        "objects.githubusercontent.com",
    }
)
_ACTIVE = frozenset({"queued", "in_progress", "waiting", "pending", "requested"})
_COMMENT = re.compile(r"<!--.*?-->", re.S)
_CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.I)
_TARGET_SECTION = re.compile(r"^##\s+Target\s*$(.*?)(?=^##\s+|\Z)", re.M | re.S | re.I)
_IMAGES = (
    re.compile(r"!\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)"),
    re.compile(r"<img\b[^>]*\bsrc=[\"']([^\"']+)[\"']", re.I),
    re.compile(r"(https?://\S+)"),
)
_AFTER = re.compile(r"!\[After\]\(([^)\s]+)\)")


class ReviewTargetError(Exception):
    pass


def target_url_from_issue(body: str) -> str | None:
    if not (match := _TARGET_SECTION.search(body)):
        return None
    section = _COMMENT.sub(" ", match.group(1))
    for pattern in _IMAGES:
        if hit := pattern.search(section):
            return hit.group(1).strip().rstrip(".,;:)>")
    return None


def after_url_from_comments(
    thread: list[dict[str, Any]], head_sha: str
) -> tuple[str | None, str | None]:
    short = head_sha[:7]
    for comment in reversed(thread):
        user = cast(dict[str, Any], comment.get("user") or {})
        body = str(comment.get("body") or "")
        if str(user.get("login") or "") != BOT or MARKER not in body or f"`{short}`" not in body:
            continue
        if "Screenshot failed" in body:
            return None, next(
                (ln.strip() for ln in body.splitlines() if "Screenshot failed" in ln), body
            )
        if hit := _AFTER.search(body):
            return hit.group(1).strip(), None
    return None, None


def _check_url(url: str, hosts: frozenset[str]) -> str:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host not in hosts:
        raise ReviewTargetError(f"untrusted host for screenshot URL: {host or url}")
    local = parsed.scheme == "http" and host in ("127.0.0.1", "localhost")
    if parsed.scheme != "https" and not local:
        raise ReviewTargetError(f"unsupported URL scheme: {parsed.scheme}")
    return host


def _fetch_image(url: str, *, hosts: frozenset[str], token: str | None) -> bytes:
    origin = _check_url(url, hosts)

    class _SafeRedirect(HTTPRedirectHandler):
        def redirect_request(  # type: ignore[override]
            self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str
        ) -> Request | None:
            new_host = _check_url(newurl, hosts)
            out = super().redirect_request(req, fp, code, msg, headers, newurl)
            if out is not None and new_host != origin:
                out.remove_header("Authorization")
            return out

    headers = {"User-Agent": "applai-review-target"}
    if token and origin in ("raw.githubusercontent.com", "github.com"):
        headers["Authorization"] = f"Bearer {token}"
    try:
        with build_opener(_SafeRedirect()).open(Request(url, headers=headers), timeout=30) as resp:
            data = resp.read(MAX_BYTES + 1)
    except (HTTPError, URLError, TimeoutError, OSError) as error:
        raise ReviewTargetError(f"could not download {url}: {error}") from error
    valid = len(data) >= 24 and data.startswith(b"\x89PNG\r\n\x1a\n")
    if len(data) > MAX_BYTES or not valid:
        raise ReviewTargetError(f"response from {url} is not a valid PNG")
    return data


def _screenshots_state(run: Run, head_sha: str) -> str:
    cmd = ["gh", "run", "list", "--workflow", "screenshots.yml", "--commit", head_sha]
    done = run([*cmd, "--limit", "10", "--json", "status"], capture_output=True, text=True)
    if done.returncode != 0:
        raise ReviewTargetError(f"could not check screenshots workflow: {done.stderr.strip()}")
    runs = cast(list[dict[str, Any]], json.loads(done.stdout or "[]"))
    statuses = [str(r.get("status") or "") for r in runs]
    return (
        "active" if any(s in _ACTIVE for s in statuses) else ("completed" if statuses else "none")
    )


def _touches_a_screen(run: Run, pr: int) -> bool:
    cmd = ["gh", "api", "--paginate", f"repos/{{owner}}/{{repo}}/pulls/{pr}/files", "--jq"]
    if (done := run([*cmd, ".[].filename"], capture_output=True, text=True)).returncode != 0:
        raise ReviewTargetError(f"could not list PR #{pr} files: {done.stderr.strip()}")
    return any(f.startswith(("frontend/", "extension/")) for f in done.stdout.split())


def _read_after(run: Run, pr: int, head_sha: str) -> str | None:
    try:
        thread = comments(run, pr)
    except subprocess.CalledProcessError as error:
        raise ReviewTargetError(f"could not read PR #{pr} comments: {error.stderr}") from error
    after_url, err = after_url_from_comments(thread, head_sha)
    if err is not None:
        raise ReviewTargetError(err)
    return after_url


def prepare_target_review(
    run: Run,
    pr: int,
    pr_body: str,
    head_sha: str,
    out_dir: Path,
    *,
    token: str | None = None,
    allowed_hosts: frozenset[str] = ALLOWED_HOSTS,
    timeout_s: float = 600.0,
    poll_s: float = 15.0,
    grace_s: float = 30.0,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> str:
    if not (match := _CLOSES.search(_COMMENT.sub(" ", pr_body))):
        return "none"
    issue = int(match.group(1))
    cmd = ["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{issue}", "--jq", ".body"]
    if (done := run(cmd, capture_output=True, text=True)).returncode != 0:
        raise ReviewTargetError(f"could not read issue #{issue}: {done.stderr.strip()}")
    if (target_url := target_url_from_issue(done.stdout)) is None:
        return "none"
    target_bytes = _fetch_image(target_url, hosts=allowed_hosts, token=token)
    short, start = head_sha[:7], monotonic()
    while (after_url := _read_after(run, pr, head_sha)) is None:
        state, elapsed = _screenshots_state(run, head_sha), monotonic() - start
        if state == "completed":
            if (after_url := _read_after(run, pr, head_sha)) is not None:
                break
            raise ReviewTargetError(f"screenshots finished without an After image for `{short}`")
        if state == "none" and elapsed >= grace_s and not _touches_a_screen(run, pr):
            return "none"  # screenshots.yml runs only on frontend/ and extension/ changes
        if elapsed >= timeout_s:
            raise ReviewTargetError(f"timed out waiting for After screenshot on `{short}`")
        sleep(poll_s)
    after_bytes = _fetch_image(after_url, hosts=allowed_hosts, token=token)
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, payload in (("target.png", target_bytes), ("after.png", after_bytes)):
        tmp = out_dir / f".{name}.tmp"
        tmp.write_bytes(payload)
        tmp.replace(out_dir / name)
    return "ready"


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Fetch ## Target and After PNGs for the reviewer.")
    p.add_argument("pr", type=int)
    p.add_argument("head_sha")
    p.add_argument("out_dir", type=Path)
    a = p.parse_args(argv)
    try:
        pr_body, token = os.environ.get("PR_BODY", ""), os.environ.get("GH_TOKEN")
        print(
            prepare_target_review(subprocess.run, a.pr, pr_body, a.head_sha, a.out_dir, token=token)
        )
    except (ReviewTargetError, ValueError, OSError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
