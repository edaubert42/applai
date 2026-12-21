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
        "<nav><button>Candidatures</button></nav><h2>En cours · 1</h2></body></html>",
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


def _gh(issue: str | None = None, files: str | None = None, err: str = "") -> screenshot.Run:
    """gh as the workflow runs it: the linked issue's body, then the PR's changed files.
    None for either one makes that call fail."""

    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        answer = files if cmd[:3] == ["gh", "pr", "diff"] else issue
        return subprocess.CompletedProcess(cmd, 0 if answer is not None else 1, answer or "", err)

    return run


def test_screen_from_issue_is_none_without_a_filled_screen_section():
    for body, want in (
        ("No section.", None),
        ("## Screen\n\n## Out of scope\n", None),
        ("## Screen\n<!-- one of review -->\n", None),
        ("## Screen\ninsights\n", "insights"),
        ("## Screen\n- `validation`\n", "validation"),
        ("## Screen\nThe `trace` tab.\n", "trace"),
        ("## Screen\nsent\n", "sent"),
        ("## Screen\ntypo_screen\n", "typo_screen"),
    ):
        assert screenshot.screen_from_issue(body) == want


def test_a_pr_without_a_filled_screen_gets_the_screen_of_its_changed_files():
    for files, want in (
        ("frontend/src/SettingsScreen.tsx\nsrc/applai/app.py\n", "settings"),
        ("frontend/src/InsightsScreen.tsx\n", "insights"),
        ("frontend/src/TraceScreen.tsx\n", "trace"),
        ("frontend/src/ReviewScreen.tsx\n", "review"),
        ("frontend/src/CorrectScreen.tsx\n", "correct"),
        ("frontend/src/CvBlock.tsx\n", "correct"),
        ("frontend/src/FinalValidationScreen.tsx\n", "validation"),
        ("frontend/src/SentPanel.tsx\n", "sent"),
        # Several match: the first in the order of the list.
        ("frontend/src/SentPanel.tsx\nfrontend/src/SettingsScreen.tsx\n", "settings"),
        ("frontend/src/CvBlock.tsx\nfrontend/src/TraceScreen.tsx\n", "trace"),
        ("src/applai/app.py\nREADME.md\n", "applications"),
        ("", "applications"),
    ):
        for issue, body in ((None, "No issue"), ("No section.", "Closes #5")):
            assert screenshot.resolve_screen(_gh(issue, files), body, 7) == want, (files, body)


def test_a_filled_screen_section_wins_over_the_changed_files():
    run = _gh("## Screen\ninsights\n", "frontend/src/SettingsScreen.tsx\n")
    assert screenshot.resolve_screen(run, "Closes #382", 7) == "insights"


def test_a_failed_gh_stops_the_screen_choice_with_its_error():
    with pytest.raises(screenshot.ScreenshotError, match="HTTP 404"):
        screenshot.resolve_screen(_gh(None, "x", "HTTP 404"), "Closes #999", 7)
    with pytest.raises(screenshot.ScreenshotError, match="HTTP 502"):
        screenshot.resolve_screen(_gh("No section.", None, "HTTP 502"), "Closes #5", 7)
    with pytest.raises(screenshot.ScreenshotError, match="HTTP 502"):
        screenshot.resolve_screen(_gh(None, None, "HTTP 502"), "No issue", 7)


def test_screen_command_prints_nothing_and_fails_when_gh_diff_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    gh = tmp_path / "gh"
    gh.write_text("#!/bin/sh\necho 'HTTP 502 diff unavailable' >&2\nexit 1\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PR_BODY", "No issue")
    monkeypatch.setenv("PR", "7")

    assert screenshot.main(["--screen"]) != 0

    seen = capsys.readouterr()
    assert seen.out == "" and "HTTP 502" in seen.err


def test_the_sent_screen_is_listed_and_opens_the_first_voir_l_envoi(tmp_path: Path):
    assert "sent" in screenshot.SCREENS
    assert "sent" in (ROOT / ".github" / "ISSUE_TEMPLATE" / "task.md").read_text()
    page = tmp_path / "page.html"
    show = (
        "document.body.insertAdjacentHTML('beforeend',"
        " '<div role=tablist aria-label=&quot;{}&quot;><button role=tab>CV</button></div>')"
    )
    page.write_text(
        "<!doctype html><html><body><nav><button>Candidatures</button></nav>"
        "<h2>En cours · 1</h2>"
        f'<button onclick="{show.format("Contenu de l&rsquo;envoi")}">Voir l&rsquo;envoi</button>'
        f'<button onclick="{show.format("Autre")}">Voir l&rsquo;envoi</button></body></html>',
        encoding="utf-8",
    )
    out = tmp_path / "sent.png"

    screenshot.capture_screen("sent", out, base=page.as_uri())

    assert _png_size(out.read_bytes())[0] == 1280
    # Without a sent application the screen never reaches its tabs: a failure, no PNG.
    broken, none = tmp_path / "broken.html", tmp_path / "none.png"
    broken.write_text(page.read_text().replace("Voir l&rsquo;envoi", "Autre"), encoding="utf-8")
    with pytest.raises(screenshot.ScreenshotError, match="sent"):
        screenshot.capture_screen("sent", none, base=broken.as_uri(), timeout_ms=500)
    assert not none.exists()


def test_the_generate_screen_is_listed_and_waits_for_the_generer_un_cv_heading(tmp_path: Path):
    assert "generate" in screenshot.SCREENS
    assert "generate" in (ROOT / ".github" / "ISSUE_TEMPLATE" / "task.md").read_text()
    assert (
        screenshot.resolve_screen(_gh(None, "frontend/src/GenerateScreen.tsx\n"), "x", 7)
        == "generate"
    )
    page = tmp_path / "page.html"
    page.write_text(
        "<!doctype html><html><body><nav><button>Générer</button></nav>"
        "<h2>Générer un CV</h2></body></html>",
        encoding="utf-8",
    )
    out = tmp_path / "generate.png"

    screenshot.capture_screen("generate", out, base=page.as_uri())

    assert _png_size(out.read_bytes())[0] == 1280
    broken, none = tmp_path / "broken.html", tmp_path / "none.png"
    broken.write_text(page.read_text().replace("Générer un CV", "Autre"), encoding="utf-8")
    with pytest.raises(screenshot.ScreenshotError, match="generate"):
        screenshot.capture_screen("generate", none, base=broken.as_uri(), timeout_ms=500)
    assert not none.exists()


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
    screenshot.push_screenshots(44, None, after, remote=str(bare))
    assert "pr-44/before.png" not in git("ls-tree", "-r", "--name-only", "screenshots")
    assert "pr-44/after.png" in git("ls-tree", "-r", "--name-only", "screenshots")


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
    new = screenshot.comment_body(
        "generate", "abcdef12", repo="o/r", pr=42, shot_sha="3333333", before=False
    )
    assert "3333333/pr-42/after.png" in new and "before.png" not in new and "not on `main`" in new
    with pytest.raises(screenshot.ScreenshotError, match="HTTP 403"):
        screenshot.upsert_comment(_stub(1, err="HTTP 403"), 42, "body")


def test_screenshots_workflow_and_real_demo_cli(tmp_path: Path):
    raw = WORKFLOW.read_text(encoding="utf-8")
    data = yaml.safe_load(raw)
    assert list(data[True].keys()) == ["pull_request"]
    assert data[True]["pull_request"]["paths"] == ["frontend/**", "extension/**"]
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
