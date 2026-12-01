"""PR frontend screenshots: tools/screenshot.py and .github/workflows/screenshots.yml (#377)."""

from __future__ import annotations

import base64
import json
import os
import socket
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import demo_gif
import pytest
import screenshot
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "screenshots.yml"
PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQVR4nGP4z8AAAAMBAQDJ/pLvAAAAAElFTkSuQmCC"
)


def _png_size(data: bytes) -> tuple[int, int]:
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    return struct.unpack(">II", data[16:24])


def _stub(rc: int, out: str = "", err: str = "") -> screenshot.Run:
    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(cmd, rc, out, err)

    return run


def test_running_demo_starts_answers_and_stops_even_on_error():
    port = 0
    with pytest.raises(RuntimeError, match="boom"), demo_gif.running_demo() as base:
        port = int(base.rsplit(":", 1)[1])
        with socket.socket() as sock:
            assert sock.connect_ex(("127.0.0.1", port)) == 0
        raise RuntimeError("boom")
    with socket.socket() as sock:
        assert port > 0 and sock.connect_ex(("127.0.0.1", port)) != 0


def test_capture_screen_and_html_write_1280px_pngs_and_fail_safely(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    page, broken = tmp_path / "page.html", tmp_path / "broken.html"
    page.write_text(
        "<!doctype html><html><body style='margin:0;height:1600px'>"
        "<nav><button>Candidatures</button></nav><h2>En attente de vous · 1</h2></body></html>",
        encoding="utf-8",
    )
    broken.write_text("<!doctype html><html><body>broken</body></html>", encoding="utf-8")
    out, html_out = tmp_path / "app.png", tmp_path / "m.png"
    screenshot.capture_screen("applications", out, base=page.as_uri())
    assert _png_size(out.read_bytes()) == (1280, 1600)
    assert screenshot.main(["--html", str(page), str(html_out)]) == 0
    assert _png_size(html_out.read_bytes()) == (1280, 1600)

    out.write_bytes(PNG_1X1)
    with pytest.raises(screenshot.ScreenshotError, match="applications"):
        screenshot.capture_screen("applications", out, base=broken.as_uri(), timeout_ms=500)
    assert out.read_bytes() == PNG_1X1
    assert screenshot.main(["unknown_tab", str(tmp_path / "nope.png")]) != 0
    assert "unknown_tab" in capsys.readouterr().err and not (tmp_path / "nope.png").exists()


def test_screen_from_issue_and_resolve_screen():
    for body, want in (
        ("No section.", "applications"),
        ("## Screen\n\n## Out of scope\n", "applications"),
        ("## Screen\ninsights\n", "insights"),
        ("## Screen\n- `validation`\n", "validation"),
        ("## Screen\nThe `trace` tab.\n", "trace"),
        ("## Screen\ntypo_screen\n", "typo_screen"),
    ):
        assert screenshot.screen_from_issue(body) == want
    assert screenshot.resolve_screen(_stub(0, "## Screen\ninsights\n"), "Closes #382") == "insights"
    assert screenshot.resolve_screen(_stub(1, err="404"), "No issue") == "applications"
    with pytest.raises(screenshot.ScreenshotError, match="HTTP 404"):
        screenshot.resolve_screen(_stub(1, err="HTTP 404"), "Closes #999")


def test_push_screenshots_manages_orphan_branch_and_rejects_empty_png(tmp_path: Path):
    bare, before, after = tmp_path / "r.git", tmp_path / "b.png", tmp_path / "a.png"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    before.write_bytes(PNG_1X1)
    after.write_bytes(PNG_1X1)

    def git(*args: str) -> list[str]:
        cmd = ["git", "--git-dir", str(bare), *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.splitlines()

    sha1 = screenshot.push_screenshots(42, before, after, remote=str(bare))
    assert sorted(git("ls-tree", "-r", "--name-only", "screenshots")) == [
        "pr-42/after.png", "pr-42/before.png",
    ]  # fmt: skip
    assert len(git("rev-list", "--parents", "-n", "1", sha1)[0].split()) == 1
    sha2 = screenshot.push_screenshots(43, before, after, remote=str(bare))
    assert sha2 != sha1 and "pr-42/after.png" in git("ls-tree", "-r", "--name-only", "screenshots")
    bad = tmp_path / "empty.png"
    bad.write_bytes(b"")
    with pytest.raises(screenshot.ScreenshotError, match="PNG"):
        screenshot.push_screenshots(42, before, bad, remote=str(bare))
    assert git("rev-parse", "screenshots")[0] == sha2


def test_push_target_and_attach_target_publish_issue_png_and_update_issue_body(tmp_path: Path):
    bare, target = tmp_path / "r.git", tmp_path / "target.png"
    subprocess.run(["git", "init", "--bare", str(bare)], check=True, capture_output=True)
    target.write_bytes(PNG_1X1)

    def git(*args: str) -> list[str]:
        cmd = ["git", "--git-dir", str(bare), *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.splitlines()

    sha = screenshot.push_target(378, target, remote=str(bare))
    assert git("ls-tree", "-r", "--name-only", "screenshots") == ["issue-378/target.png"]
    bad = tmp_path / "bad.png"
    bad.write_bytes(b"not a png")
    with pytest.raises(screenshot.ScreenshotError, match="PNG"):
        screenshot.push_target(378, bad, remote=str(bare))
    assert git("rev-parse", "screenshots")[0] == sha

    issue_body = (
        "## What to build\nHi.\n\n## Target\n\n<!-- Optional -->\n\n## Difficulty\nNormal.\n"
    )
    patched: list[str] = []

    def fake_gh(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "-X" not in cmd:
            return subprocess.CompletedProcess(cmd, 0, issue_body, "")
        patched.append(json.loads(kwargs["input"])["body"])
        return subprocess.CompletedProcess(cmd, 0, "{}", "")

    link = f"![Target](https://raw.githubusercontent.com/o/r/{sha}/issue-378/target.png)"
    screenshot.attach_target(fake_gh, 378, link)
    assert len(patched) == 1 and link in patched[0] and "## Difficulty" in patched[0]
    issue_body = patched[0]
    screenshot.attach_target(fake_gh, 378, link)  # retry is idempotent
    assert patched[-1].count("## Target") == 1 and patched[-1].count(link) == 1
    with pytest.raises(screenshot.ScreenshotError, match="HTTP 403"):
        screenshot.attach_target(_stub(1, err="HTTP 403"), 378, link)


def test_target_cli_falls_back_to_github_token_and_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    target = tmp_path / "target.png"
    target.write_bytes(PNG_1X1)
    seen: dict[str, Any] = {}

    def fake_push(issue: int, png: Path, *, remote: str, token: str | None = None) -> str:
        seen.update(issue=issue, png=png, remote=remote, token=token)
        return "abc1234"

    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GH_REPO", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "tok-example")
    monkeypatch.setenv("GITHUB_REPOSITORY", "o/r")
    monkeypatch.setattr(screenshot, "push_target", fake_push)
    assert screenshot.main(["--target", "378", str(target), "--root", str(tmp_path)]) == 0
    assert seen == {
        "issue": 378,
        "png": target,
        "remote": "https://github.com/o/r.git",
        "token": "tok-example",
    }
    assert "o/r/abc1234/issue-378/target.png" in capsys.readouterr().out


def test_upsert_comment_updates_one_comment_and_replaces_stale_images_on_failure():
    calls: list[list[str]] = []
    existing: list[dict[str, Any]] = []

    def fake_run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if "issues/42/comments?per_page=100" in " ".join(cmd):
            return subprocess.CompletedProcess(cmd, 0, "\n".join(map(json.dumps, existing)), "")
        body = next(a[5:] for a in cmd if a.startswith("body="))
        if "PATCH" in cmd:
            existing[0]["body"] = body
        else:
            existing.append({"id": 77, "user": {"login": "github-actions[bot]"}, "body": body})
        return subprocess.CompletedProcess(cmd, 0, "{}", "")

    for head, shot in (("abcdef12", "1111111"), ("fedcba98", "2222222")):
        body = screenshot.comment_body("insights", head, repo="o/r", pr=42, shot_sha=shot)
        screenshot.upsert_comment(fake_run, 42, body)
    assert len(existing) == 1 and any("PATCH" in c and "comments/77" in " ".join(c) for c in calls)
    assert "2222222/pr-42/before.png" in existing[0]["body"]
    assert "2222222/pr-42/after.png" in existing[0]["body"]
    screenshot.upsert_comment(
        fake_run, 42, screenshot.comment_body("insights", "deadbeef", error="timed out")
    )
    assert len(existing) == 1 and "timed out" in existing[0]["body"]
    assert "after.png" not in existing[0]["body"]
    with pytest.raises(screenshot.ScreenshotError, match="HTTP 403"):
        screenshot.upsert_comment(_stub(1, err="HTTP 403"), 42, "body")


def test_screenshots_workflow_and_real_demo_cli(tmp_path: Path):
    raw = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert list(data[True].keys()) == ["pull_request"]
    assert data[True]["pull_request"]["paths"] == ["frontend/**"]
    assert data["permissions"] == {} and "secrets." not in raw
    perms = data["jobs"]["screenshots"]["permissions"]
    assert perms["contents"] == "write" and perms["pull-requests"] == "write"
    if (ROOT / "frontend" / "dist").is_dir():
        out = tmp_path / "applications.png"
        env = {k: v for k, v in os.environ.items() if not k.startswith("APPLAI_")}
        done = subprocess.run(
            [sys.executable, str(ROOT / "tools" / "screenshot.py"), "applications", str(out)],
            cwd=ROOT, env=env, capture_output=True, text=True,
        )  # fmt: skip
        assert done.returncode == 0, done.stderr
        assert _png_size(out.read_bytes())[0] == 1280 and _png_size(out.read_bytes())[1] > 400
