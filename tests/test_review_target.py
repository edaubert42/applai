"""Target vs After screenshot preparation for the reviewer agent (#378)."""

from __future__ import annotations

import base64
import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import review_target

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)
SHA, LOCAL = "abcdef1234567890", frozenset({"127.0.0.1"})


class _ImageServer:
    def __init__(self, routes: dict[str, tuple[int, bytes]]) -> None:
        self.routes = routes

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                status, body = routes.get(self.path, (404, b"not found"))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:
                return

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self._httpd.server_address[1]}"
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def __enter__(self) -> _ImageServer:
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


def _bot(body: str, login: str = "github-actions[bot]") -> dict[str, Any]:
    return {"id": 1, "user": {"login": login}, "body": body}


def _stub(
    issue_out: str, comment_out: str = "", rc: int = 0, files_out: str = "src/app.py\n"
) -> review_target.Run:
    def _run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        if rc != 0:
            return subprocess.CompletedProcess(cmd, rc, "", "HTTP 500")
        j = " ".join(cmd)
        if "pulls/9/files" in j:
            return subprocess.CompletedProcess(cmd, 0, files_out, "")
        out = issue_out if "issues/378" in j else (comment_out if "comments" in j else "[]")
        return subprocess.CompletedProcess(cmd, 0, out, "")

    return _run


def test_target_url_from_issue_and_after_url_from_comments():
    raw = "https://raw.githubusercontent.com/o/r/abc/issue-1/target.png"
    assert review_target.target_url_from_issue("No target.") is None
    assert review_target.target_url_from_issue(f"## Target\n<!-- ![T]({raw}) -->\n") is None
    for body in (f"## Target\n![T]({raw})", f'## Target\n<img src="{raw}" />', f"## Target\n{raw}"):
        assert review_target.target_url_from_issue(body) == raw

    after = "https://raw.githubusercontent.com/o/r/1/pr-9/after.png"
    ok = f"<!-- applai-screenshots -->\n(`abcdef1`)\n![After]({after})"
    err = "<!-- applai-screenshots -->\nScreenshot failed (`abcdef1`): timed out"
    assert review_target.after_url_from_comments([], SHA) == (None, None)
    assert review_target.after_url_from_comments([_bot(ok, "other")], SHA) == (None, None)
    stale = ok.replace("abcdef1", "0000000")
    assert review_target.after_url_from_comments([_bot(stale)], SHA) == (None, None)
    assert review_target.after_url_from_comments([_bot(ok)], SHA) == (after, None)
    url, reason = review_target.after_url_from_comments([_bot(err)], SHA)
    assert url is None and reason is not None and "timed out" in reason


def test_prepare_skips_without_issue_or_target(tmp_path: Path):
    def boom(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        raise AssertionError(cmd)

    assert review_target.prepare_target_review(boom, 9, "No issue", SHA, tmp_path) == "none"
    run = _stub("## What to build\nHi.\n")
    assert review_target.prepare_target_review(run, 9, "Closes #378", SHA, tmp_path) == "none"
    assert not (tmp_path / "target.png").exists() and not (tmp_path / "after.png").exists()


def test_prepare_reviews_without_images_when_no_screenshots_run_starts(tmp_path: Path):
    # A PR outside frontend/ and extension/ never triggers screenshots.yml.
    now = [0.0]
    with _ImageServer({"/t.png": (200, PNG)}) as srv:
        res = review_target.prepare_target_review(
            _stub(f"## Target\n![T]({srv.base}/t.png)\n"), 9, "Closes #378", SHA, tmp_path,
            allowed_hosts=LOCAL, sleep=lambda s: now.__setitem__(0, now[0] + s),
            monotonic=lambda: now[0], poll_s=15.0, grace_s=30.0,
        )  # fmt: skip
    assert res == "none"
    assert not (tmp_path / "target.png").exists() and not (tmp_path / "after.png").exists()


@pytest.mark.parametrize("changed", ["frontend/src/App.tsx", "extension/panel/cv.js"])
def test_prepare_fails_when_a_screen_prs_screenshots_run_never_starts(tmp_path: Path, changed: str):
    # A PR that changes a screen and whose run is late waits past the grace, then fails loudly.
    now = [0.0]
    with _ImageServer({"/t.png": (200, PNG)}) as srv:
        run = _stub(f"## Target\n![T]({srv.base}/t.png)\n", files_out=f"{changed}\n")
        with pytest.raises(review_target.ReviewTargetError, match="timed out"):
            review_target.prepare_target_review(
                run, 9, "Closes #378", SHA, tmp_path, allowed_hosts=LOCAL,
                sleep=lambda s: now.__setitem__(0, now[0] + s), monotonic=lambda: now[0],
                poll_s=15.0, grace_s=30.0, timeout_s=120.0,
            )  # fmt: skip
    assert now[0] >= 120.0
    assert not (tmp_path / "target.png").exists() and not (tmp_path / "after.png").exists()


def test_prepare_waits_for_screenshots_and_downloads_both_pngs(tmp_path: Path):
    t_bytes, a_bytes = PNG + b"T", PNG + b"A"
    with _ImageServer({"/t.png": (200, t_bytes), "/a.png": (200, a_bytes)}) as srv:
        c = json.dumps(
            _bot(f"<!-- applai-screenshots -->\n(`{SHA[:7]}`)\n![After]({srv.base}/a.png)")
        )
        polls, now = 0, [0.0]

        def gh(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
            nonlocal polls
            j = " ".join(cmd)
            if "issues/378" in j:
                return subprocess.CompletedProcess(
                    cmd, 0, f"## Target\n![T]({srv.base}/t.png)\n", ""
                )
            if "comments" in j:
                polls += 1
                return subprocess.CompletedProcess(cmd, 0, c if polls >= 2 else "", "")
            st = "in_progress" if polls < 2 else "completed"
            return subprocess.CompletedProcess(cmd, 0, json.dumps([{"status": st}]), "")

        res = review_target.prepare_target_review(
            gh, 9, "Closes #378", SHA, tmp_path, allowed_hosts=LOCAL,
            sleep=lambda s: now.__setitem__(0, now[0] + s), monotonic=lambda: now[0],
            poll_s=1.0, grace_s=0.0, timeout_s=10.0,
        )  # fmt: skip
        assert res == "ready" and polls == 2
        assert (tmp_path / "target.png").read_bytes() == t_bytes
        assert (tmp_path / "after.png").read_bytes() == a_bytes


def test_prepare_fails_loudly_leaves_no_partial_files_and_retries_safely(tmp_path: Path):
    def prep(run: review_target.Run, hosts: frozenset[str] = LOCAL) -> str:
        return review_target.prepare_target_review(
            run, 9, "Closes #378", SHA, tmp_path, allowed_hosts=hosts, grace_s=0.0
        )

    with pytest.raises(review_target.ReviewTargetError, match="HTTP 500"):
        prep(_stub("", rc=1))
    with pytest.raises(review_target.ReviewTargetError, match="untrusted host"):
        prep(
            _stub("## Target\n![T](https://evil.example.org/t.png)\n"), review_target.ALLOWED_HOSTS
        )

    with _ImageServer({"/t.png": (200, PNG), "/a.png": (200, b"<html>404</html>")}) as srv:
        issue = f"## Target\n![T]({srv.base}/t.png)\n"
        err = json.dumps(
            _bot(f"<!-- applai-screenshots -->\nScreenshot failed (`{SHA[:7]}`): crash")
        )
        with pytest.raises(review_target.ReviewTargetError, match="crash"):
            prep(_stub(issue, err))
        ok = json.dumps(
            _bot(f"<!-- applai-screenshots -->\n(`{SHA[:7]}`)\n![After]({srv.base}/a.png)")
        )
        with pytest.raises(review_target.ReviewTargetError, match="valid PNG"):
            prep(_stub(issue, ok))
        srv.routes["/a.png"] = (200, b"\xff\xd8\xff" + b"\x00" * 30)  # JPEG rejected for .png path
        with pytest.raises(review_target.ReviewTargetError, match="valid PNG"):
            prep(_stub(issue, ok))
        assert not (tmp_path / "target.png").exists() and not (tmp_path / "after.png").exists()

        srv.routes["/a.png"] = (200, PNG)
        assert prep(_stub(issue, ok)) == "ready"
        assert (tmp_path / "target.png").read_bytes() == PNG
        assert (tmp_path / "after.png").read_bytes() == PNG
