"""Capture PNG screenshots of `applai demo`, the extension's side panel (tools/panel_screen.py) or
local HTML, and publish PR diffs.

Usage: python3 tools/screenshot.py SCREEN [OUT] | --html FILE [OUT] | --screen
       | --target ISSUE PNG [--repo OWNER/REPO] [--attach]
       | --publish PR REPO HEAD SCREEN BEFORE AFTER | --comment-error PR HEAD SCREEN REASON
"""

from __future__ import annotations

import argparse
import base64
import fnmatch
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from contextlib import nullcontext
from functools import partial
from pathlib import Path
from re import Pattern
from tempfile import TemporaryDirectory
from typing import Any, cast

import panel_screen
from demo_gif import ROOT, running_demo, ui_labels
from playwright.sync_api import Browser, Locator, Page, ViewportSize
from playwright.sync_api import Error as PlaywrightError
from questions import BOT, comments

from applai.texts.pdf.printing import run_in_chromium

Run = Callable[..., subprocess.CompletedProcess[str]]
_ROUND_SCREENS = ("rounds", "debrief", "training")
SCREENS = (
    "review", "applications", "validation", "correct", "trace", "settings", "insights", "sent",
    "generate", *_ROUND_SCREENS, *panel_screen.SCREENS,
)  # fmt: skip
DEFAULT_SCREEN, BRANCH, MARKER = "applications", "screenshots", "<!-- applai-screenshots -->"
# The screen of a changed file (its path's end), in the order that settles a PR changing several.
_FILE_SCREENS = (
    ("SettingsScreen.tsx", "settings"), ("InsightsScreen.tsx", "insights"),
    ("TraceScreen.tsx", "trace"), ("ReviewScreen.tsx", "review"),
    ("CorrectScreen.tsx", "correct"), ("CvBlock.tsx", "correct"),
    ("FinalValidationScreen.tsx", "validation"),
    ("Rounds.tsx", "rounds"), ("RoundForm.tsx", "rounds"), ("PrepSheet.tsx", "rounds"),
    ("RoundButton.tsx", "rounds"), ("Debrief.tsx", "debrief"),
    ("Training.tsx", "training"), ("TrainingAttempt.tsx", "training"),
    ("SentPanel.tsx", "sent"), ("SentParts.tsx", "sent"),
    ("GenerateScreen.tsx", "generate"),
    ("extension/panel/cv.js", "panel-cv"), ("extension/panel/infos.js", "panel-infos"),
    ("extension/panel/answers.js", "panel-answer"), ("extension/panel*", "panel"),
)  # fmt: skip
VIEWPORT, TIMEOUT_MS = ViewportSize(width=1280, height=900), 15_000
_CLOSES = re.compile(r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\s+#(\d+)\b", re.I)
_SECTION = re.compile(r"^##\s+Screen\s*$(.*?)(?=^##\s+|\Z)", re.M | re.S | re.I)
_TARGET_SECTION = re.compile(r"^##\s+Target\s*$.*?(?=^##\s+|\Z)", re.M | re.S | re.I)
_ORIGIN_REPO = re.compile(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?$")
_SETTLE_JS = (
    "async () => { await document.fonts.ready; await Promise.all(Array.from(document.images)"
    ".map(i => i.complete ? null : new Promise(r => { i.onload = i.onerror = r; }))); }"
)
LABELS = ui_labels("screenshot")
_TAB_WAIT = {
    "insights": (LABELS["insights_tab"], (LABELS["autonomy"], LABELS["costs"])),
    "settings": (LABELS["settings_tab"], (LABELS["appearance"],)),
    "generate": (LABELS["generate_tab"], (LABELS["generate_cv"],)),
}


class ScreenshotError(Exception):
    pass


def _check_png(data: bytes) -> None:
    if len(data) < 24 or not data.startswith(b"\x89PNG\r\n\x1a\n"):
        raise ScreenshotError("empty or invalid PNG")


def _open_panel(rows: Locator) -> None:
    """A sent application's title opens its panel."""
    rows.get_by_role("heading").get_by_role("button").first.click()


def _row_action(page: Page, name: Pattern[str]) -> None:
    """Click an action of the first row that has it: on the row, or behind its « ⋯ »."""
    has = page.get_by_role("button", name=name, include_hidden=True)
    row = page.get_by_role("listitem").filter(has=has).first
    row.wait_for()
    button = row.get_by_role("button", name=name)
    if not button.is_visible():
        row.get_by_label(LABELS["more"]).click()
    button.click()


def _open_round_screen(page: Page, screen: str) -> None:
    """From the board, the panel of the application with an interview round, then the screen."""
    page.get_by_role("button", name=LABELS["in_process_toggle"]).click()
    row = page.get_by_role("listitem").filter(has_text=LABELS["round_position"])
    _open_panel(row)
    panel = page.get_by_role("tabpanel")
    if screen == "rounds":
        panel.get_by_role("heading", name=LABELS["prep_sheet_checks"]).wait_for()
        panel.get_by_role("button", name=LABELS["add_round"]).click()
        panel.get_by_role("heading", name=LABELS["add_round"]).wait_for()
    elif screen == "debrief":
        panel.get_by_role("button", name=LABELS["round_done"]).click()  # changes the demo
        # said once the board, loaded again, shows the round done
        panel.get_by_role("heading", name=LABELS["debrief_changes"]).wait_for()
    else:
        panel.get_by_role("button", name=LABELS["training"]).click()
        # it opens on a question not tried: a tried one also shows its attempt and feedback
        panel.locator("button:has([data-done=true])").first.click()
        panel.get_by_role("heading", name=LABELS["feedback_works"]).wait_for()


def _open_screen(page: Page, base: str, screen: str) -> None:
    errors: list[object] = []
    page.on("pageerror", lambda err: errors.append(err))
    page.goto(base, wait_until="domcontentloaded")
    page.get_by_role("navigation").wait_for()
    if screen in ("applications", "correct", "validation", "sent", "trace", *_ROUND_SCREENS):
        page.get_by_role("button", name=LABELS["applications_tab"]).click()
        board = page.get_by_role("button", name=LABELS["to_finalize"])
        back = page.get_by_role("button", name=LABELS["back"])
        board.or_(back).first.wait_for()
        if back.is_visible():
            back.click()
        board.wait_for()
    if screen == "correct":
        _row_action(page, LABELS["correct"])
        page.get_by_role("button", name=LABELS["validate_answers"]).wait_for()
    elif screen == "validation":
        _row_action(page, LABELS["check"])
        page.get_by_role("heading", name=LABELS["problems"]).wait_for()
    elif screen == "sent":
        page.get_by_role("button", name=LABELS["sent_toggle"]).click()
        _open_panel(page.get_by_role("listitem"))
        page.get_by_role("tablist", name=LABELS["sent_tabs"]).wait_for()
    elif screen in _ROUND_SCREENS:
        _open_round_screen(page, screen)
    elif screen == "review":
        # main still names the tab « À revoir » when the before shot is taken
        page.get_by_role("button", name=LABELS["review_tab"]).click()
        page.locator("[data-row-id]").first.or_(page.get_by_text(LABELS["no_offer"])).wait_for()
    elif screen == "trace":
        page.get_by_label(LABELS["more"]).first.click()
        page.get_by_role("button", name=LABELS["trace"]).first.click()
        page.get_by_test_id("trace-total").wait_for()
    elif screen in _TAB_WAIT:
        tab, headings = _TAB_WAIT[screen]
        page.get_by_role("button", name=tab).click()
        for title in headings:
            page.get_by_role("heading", name=title).wait_for()
    if errors:
        raise ScreenshotError(f"screen '{screen}' raised a page error: {errors[0]}")


def _render(out: Path, label: str, load: Callable[[Page], object], timeout_ms: int) -> None:
    def _capture(browser: Browser) -> bytes:
        page = browser.new_page(viewport=VIEWPORT, color_scheme="dark", locale="fr-FR")
        try:
            page.set_default_timeout(timeout_ms)
            load(page)
            page.evaluate(_SETTLE_JS)
            return page.screenshot(full_page=True)
        finally:
            page.close()

    try:
        data = run_in_chromium(_capture)
    except PlaywrightError as error:
        raise ScreenshotError(f"{label} failed to load: {error}") from error
    _check_png(data)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(data)


def capture_screen(
    screen: str,
    out: Path,
    *,
    base: str | None = None,
    root: Path = ROOT,
    timeout_ms: int = TIMEOUT_MS,
) -> None:
    if screen not in SCREENS:
        raise ScreenshotError(f"unknown screen '{screen}'; expected {', '.join(SCREENS)}")
    try:
        if screen in panel_screen.SCREENS:  # no demo: it refuses the extension's routes
            opened = partial(panel_screen.open_panel, root=root, screen=screen)
            return _render(out, f"screen '{screen}'", opened, timeout_ms)
        with nullcontext(base) if base is not None else running_demo(root=root) as url:
            _render(out, f"screen '{screen}'", lambda p: _open_screen(p, url, screen), timeout_ms)
    except RuntimeError as error:
        raise ScreenshotError(f"screen '{screen}' failed to load: {error}") from error


def capture_html(html_path: Path, out: Path, *, timeout_ms: int = TIMEOUT_MS) -> None:
    if not html_path.is_file():
        raise ScreenshotError(f"HTML file not found: {html_path}")
    uri = html_path.resolve().as_uri()
    _render(out, f"HTML '{html_path}'", lambda p: p.goto(uri, wait_until="load"), timeout_ms)


def screen_from_issue(body: str) -> str | None:
    """The screen a filled `## Screen` section names, None when it is absent or empty."""
    if not (match := _SECTION.search(body)):
        return None
    lines = [
        t for raw in match.group(1).splitlines()
        if (t := raw.strip().lstrip("-* ").strip()) and not t.startswith("<!--")
    ]  # fmt: skip
    if not lines:
        return None
    token = lines[0].split()[0].strip("`.,:;()[]").lower()
    if token in SCREENS:
        return token
    quoted = [q.strip().lower() for q in re.findall(r"`([^`]+)`", match.group(1))]
    return next((name for name in quoted if name in SCREENS), None if token == "none" else token)


def screen_from_files(files: Sequence[str]) -> str:
    paths = [f"/{file}" for file in files]
    found = (screen for end, screen in _FILE_SCREENS if fnmatch.filter(paths, f"*/{end}"))
    return next(found, DEFAULT_SCREEN)


def resolve_screen(run: Run, pr_body: str, pr: int | str) -> str:
    """The linked issue's `## Screen` when filled, else the screen of the PR's changed files."""
    if match := _CLOSES.search(pr_body):
        issue = int(match.group(1))
        cmd = ["gh", "api", f"repos/{{owner}}/{{repo}}/issues/{issue}", "--jq", ".body"]
        done = run(cmd, capture_output=True, text=True)
        if done.returncode != 0:
            raise ScreenshotError(f"could not read issue #{issue}: {done.stderr.strip()}")
        if screen := screen_from_issue(done.stdout):
            return screen
    done = run(["gh", "pr", "diff", str(pr), "--name-only"], capture_output=True, text=True)
    if done.returncode != 0:
        raise ScreenshotError(f"could not read the files of PR #{pr}: {done.stderr.strip()}")
    return screen_from_files(done.stdout.split())


def _git(
    cwd: Path, env: dict[str, str], *args: str, check: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=cwd, env=env, check=check, capture_output=True, text=True
    )


def _push_files(
    folder_name: str,
    files: dict[str, bytes],
    message: str,
    *,
    remote: str,
    token: str | None = None,
    attempts: int = 3,
) -> str:
    for data in files.values():
        _check_png(data)
    env = dict(os.environ)
    if token and remote.startswith("https://github.com/"):
        auth = base64.b64encode(f"x-access-token:{token}".encode()).decode("ascii")
        env.update(
            GIT_CONFIG_COUNT="1",
            GIT_CONFIG_KEY_0="http.https://github.com/.extraheader",
            GIT_CONFIG_VALUE_0=f"AUTHORIZATION: basic {auth}",
        )
    email, last_err = f"41898282+{BOT}@users.noreply.github.com", ""
    for _ in range(attempts):
        with TemporaryDirectory() as tmp:
            repo = Path(tmp)
            _git(repo, env, "init", "-q")
            fetched = _git(repo, env, "fetch", "--depth=1", remote, BRANCH, check=False)
            if fetched.returncode == 0:
                _git(repo, env, "checkout", "-q", "-B", BRANCH, "FETCH_HEAD")
            elif "couldn't find remote ref" in fetched.stderr:
                _git(repo, env, "checkout", "-q", "--orphan", BRANCH)
            else:
                raise ScreenshotError(f"could not reach {BRANCH}: {fetched.stderr.strip()}")
            folder = repo / folder_name
            folder.mkdir(exist_ok=True)
            for name, data in files.items():
                (folder / name).write_bytes(data)
            _git(repo, env, "add", folder_name)
            if _git(repo, env, "diff", "--cached", "--quiet", check=False).returncode != 0:
                _git(
                    repo, env, "-c", f"user.name={BOT}", "-c", f"user.email={email}",
                    "commit", "-q", "-m", message,
                )  # fmt: skip
            sha = _git(repo, env, "rev-parse", "HEAD").stdout.strip()
            pushed = _git(repo, env, "push", remote, f"HEAD:refs/heads/{BRANCH}", check=False)
            if pushed.returncode == 0:
                return sha
            last_err = pushed.stderr.strip()
    raise ScreenshotError(f"push to {BRANCH} failed: {last_err}")


def push_screenshots(
    pr: int,
    before: Path | None,
    after: Path,
    *,
    remote: str,
    token: str | None = None,
    attempts: int = 3,
) -> str:
    files = {"after.png": after.read_bytes()}
    if before is not None:
        files["before.png"] = before.read_bytes()
    return _push_files(
        f"pr-{pr}", files, f"PR #{pr} screenshots", remote=remote, token=token, attempts=attempts
    )


def push_target(
    issue: int, png: Path, *, remote: str, token: str | None = None, attempts: int = 3
) -> str:
    return _push_files(
        f"issue-{issue}", {"target.png": png.read_bytes()}, f"Issue #{issue} target",
        remote=remote, token=token, attempts=attempts,
    )  # fmt: skip


def attach_target(run: Run, issue: int, markdown_link: str) -> None:
    ep = f"repos/{{owner}}/{{repo}}/issues/{issue}"
    if (read := run(["gh", "api", ep, "--jq", ".body"], capture_output=True, text=True)).returncode:
        raise ScreenshotError(f"could not read issue #{issue}: {read.stderr.strip()}")
    body, block = read.stdout, f"## Target\n\n{markdown_link}\n\n"
    updated = (
        _TARGET_SECTION.sub(lambda _: block, body, count=1).rstrip() + "\n"
        if _TARGET_SECTION.search(body)
        else body.rstrip() + f"\n\n{block.rstrip()}\n"
    )
    patch = run(
        ["gh", "api", "-X", "PATCH", ep, "--input", "-"],
        input=json.dumps({"body": updated}), capture_output=True, text=True,
    )  # fmt: skip
    if patch.returncode != 0:
        raise ScreenshotError(f"could not update issue #{issue}: {patch.stderr.strip()}")


def _gh_token() -> str | None:
    return os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or None


def _resolve_repo_and_remote(repo_arg: str | None, root: Path) -> tuple[str, str]:
    origin = _git(root, dict(os.environ), "config", "--get", "remote.origin.url", check=False)
    url = origin.stdout.strip() if origin.returncode == 0 else ""
    repo = repo_arg or os.environ.get("GH_REPO") or os.environ.get("GITHUB_REPOSITORY") or ""
    if not repo and (match := _ORIGIN_REPO.search(url)):
        repo = match.group(1)
    if not repo:
        raise ScreenshotError("could not determine owner/repo; pass --repo OWNER/REPO")
    remote = f"https://github.com/{repo}.git" if _gh_token() or not url else url
    return repo, remote


def comment_body(
    screen: str,
    head_sha: str,
    *,
    repo: str = "",
    pr: int = 0,
    shot_sha: str = "",
    error: str = "",
    before: bool = True,
) -> str:
    short = head_sha[:7]
    if error:
        return f"{MARKER}\nScreenshot failed (`{screen}` on `{short}`): {error.strip()}"
    base = f"https://raw.githubusercontent.com/{repo}/{shot_sha}/pr-{pr}"
    if not before:
        return (
            f"{MARKER}\nScreen: `{screen}` (`{short}`; not on `main`, a new screen)\n\n"
            f"| After (`{short}`) |\n|---|\n| ![After]({base}/after.png) |"
        )
    return (
        f"{MARKER}\nScreen: `{screen}` (`{short}` vs `main`)\n\n"
        f"| Before (`main`) | After (`{short}`) |\n|---|---|\n"
        f"| ![Before]({base}/before.png) | ![After]({base}/after.png) |"
    )


def upsert_comment(run: Run, pr: int, body: str) -> None:
    try:
        thread = comments(run, pr)
    except subprocess.CalledProcessError as error:
        raise ScreenshotError(f"comment failed: {(error.stderr or '').strip()}") from error
    existing = next(
        (
            int(c["id"])
            for c in thread
            if str(cast(dict[str, Any], c.get("user") or {}).get("login") or "") == BOT
            and MARKER in str(c.get("body") or "")
        ),
        None,
    )
    method = "PATCH" if existing is not None else "POST"
    ep = f"issues/comments/{existing}" if existing is not None else f"issues/{pr}/comments"
    cmd = ["gh", "api", "-X", method, f"repos/{{owner}}/{{repo}}/{ep}", "-f", f"body={body}"]
    if (done := run(cmd, capture_output=True, text=True)).returncode != 0:
        raise ScreenshotError(f"comment failed: {done.stderr.strip()}")


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--html", type=Path)
    p.add_argument("--root", type=Path, default=ROOT)
    p.add_argument("--screen", action="store_true")
    p.add_argument("--target", nargs=2, metavar=("ISSUE", "PNG"))
    p.add_argument("--repo")
    p.add_argument("--attach", action="store_true")
    p.add_argument("--publish", nargs=6)
    p.add_argument("--comment-error", nargs=4)
    p.add_argument("pos", nargs="*")
    a = p.parse_args(argv)
    try:
        if a.screen:
            pr_body, pr = os.environ.get("PR_BODY", ""), os.environ.get("PR", "")
            print(resolve_screen(subprocess.run, pr_body, pr))
        elif a.target:
            issue, png = int(a.target[0]), Path(a.target[1])
            repo, remote = _resolve_repo_and_remote(a.repo, a.root)
            sha = push_target(issue, png, remote=remote, token=_gh_token())
            link = f"![Target](https://raw.githubusercontent.com/{repo}/{sha}/issue-{issue}/target.png)"
            if a.attach:
                attach_target(subprocess.run, issue, link)
            print(link)
        elif a.publish:
            pr_s, repo, head, screen, before_s, after_s = a.publish
            pr, remote = int(pr_s), f"https://github.com/{repo}.git"
            # the workflow leaves no before.png when the screen does not load on main
            before = Path(before_s) if Path(before_s).exists() else None
            sha = push_screenshots(pr, before, Path(after_s), remote=remote, token=_gh_token())
            body = comment_body(
                screen, head, repo=repo, pr=pr, shot_sha=sha, before=before is not None
            )
            upsert_comment(subprocess.run, pr, body)
        elif a.comment_error:
            pr_s, head, screen, reason = a.comment_error
            upsert_comment(subprocess.run, int(pr_s), comment_body(screen, head, error=reason))
        elif a.html is not None and len(a.pos) <= 1:
            capture_html(a.html, Path(a.pos[0]) if a.pos else a.html.with_suffix(".png"))
        elif a.html is None and 1 <= len(a.pos) <= 2:
            out = Path(a.pos[1]) if len(a.pos) == 2 else Path(f"{a.pos[0]}.png")
            capture_screen(a.pos[0], out, root=a.root)
        else:
            raise ScreenshotError("usage: screenshot.py SCREEN [OUT] | --html FILE [OUT]")
    except (ScreenshotError, ValueError, OSError) as error:
        print(f"FAIL: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
