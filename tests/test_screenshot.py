"""PR frontend screenshots: tools/screenshot.py and .github/workflows/screenshots.yml (#377)."""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
from pathlib import Path
from typing import Any

import demo_gif
import panel_screen
import pytest
import screenshot
import yaml
from playwright.sync_api import Browser

from applai.apply.copilot_infos import Info
from applai.apply.copilot_status import File, Status
from applai.texts.correct import Answer, Draft
from applai.texts.gate.cv import CvChangeView
from applai.texts.pdf.printing import run_in_chromium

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
        "<nav><button>Candidatures</button></nav><button>À finaliser 1</button></body></html>",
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
        ("## Screen\nNone.\n", None),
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
        # The extension's side panel: a file of its own screen, else the overview; web first.
        ("extension/panel/cv.js\n", "panel-cv"),
        ("extension/panel/infos.js\n", "panel-infos"),
        ("extension/panel/answers.js\n", "panel-answer"),
        ("extension/panel.html\n", "panel"),
        ("extension/panel.css\nextension/manifest.json\n", "panel"),
        ("extension/panel.js\n", "panel"),
        ("extension/panel/overview.js\n", "panel"),
        ("extension/panel.css\nextension/panel.js\nextension/panel/infos.js\n", "panel-infos"),
        ("extension/panel/cv.js\nfrontend/src/SentPanel.tsx\n", "sent"),
        ("extension/background/tabs.js\nsrc/applai/cv.js\n", "applications"),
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


def test_the_sent_screen_is_listed_and_opens_the_first_title(tmp_path: Path):
    assert "sent" in screenshot.SCREENS
    assert "sent" in (ROOT / ".github" / "ISSUE_TEMPLATE" / "task.md").read_text()
    page = tmp_path / "page.html"
    show = (
        "document.body.insertAdjacentHTML('beforeend',"
        " '<div role=tablist aria-label=&quot;{}&quot;><button role=tab>CV</button></div>')"
    )
    page.write_text(
        "<!doctype html><html><body><nav><button>Candidatures</button></nav>"
        "<button>À finaliser 1</button>"
        # The sent applications are on screen once their toggle is chosen.
        "<button onclick=\"document.getElementById('rows').hidden=false\">Envoyées 2</button>"
        "<ul id=rows hidden>"
        f'<li><h3><button onclick="{show.format("Contenu de l&rsquo;envoi")}">Cariste</button></h3>'
        f'</li><li><h3><button onclick="{show.format("Autre")}">Magasinier</button></h3></li></ul>'
        "</body></html>",
        encoding="utf-8",
    )
    out = tmp_path / "sent.png"

    screenshot.capture_screen("sent", out, base=page.as_uri())

    assert _png_size(out.read_bytes())[0] == 1280
    # Without a sent application the screen never reaches its tabs: a failure, no PNG.
    broken, none = tmp_path / "broken.html", tmp_path / "none.png"
    broken.write_text(page.read_text().replace("<h3>", "<p>"), encoding="utf-8")
    with pytest.raises(screenshot.ScreenshotError, match="sent"):
        screenshot.capture_screen("sent", none, base=broken.as_uri(), timeout_ms=500)
    assert not none.exists()


def test_the_trace_screen_opens_the_applications_tab_then_the_first_trace(tmp_path: Path):
    page = tmp_path / "page.html"
    page.write_text(
        # The app opens on Offers: the board is on screen once its tab is chosen.
        "<!doctype html><html><body><nav>"
        "<button onclick=\"document.getElementById('board').hidden=false\">Candidatures</button>"
        "</nav><div id=board hidden><button>À finaliser 1</button>"
        "<details><summary aria-label='Plus d&rsquo;actions'>⋯</summary>"
        "<button onclick=\"document.body.insertAdjacentHTML('beforeend',"
        " '<p data-testid=trace-total>0 $</p>')\">Trace</button></details></div></body></html>",
        encoding="utf-8",
    )
    out = tmp_path / "trace.png"

    screenshot.capture_screen("trace", out, base=page.as_uri(), timeout_ms=2000)

    assert _png_size(out.read_bytes())[0] == 1280


@pytest.mark.parametrize(
    ("screen", "action", "shown"),
    [
        ("correct", "Corriger", "<button>Valider les réponses</button>"),
        ("validation", "Vérifier", "<h2>Points signalés par la Relecture</h2>"),
    ],
)
def test_a_screen_opens_from_the_menu_of_the_row_that_has_its_action(
    tmp_path: Path, screen: str, action: str, shown: str
):
    page = tmp_path / "page.html"
    menu = "<li><details><summary aria-label='Plus d&rsquo;actions'>⋯</summary>{}</details></li>"
    opens = f"document.body.insertAdjacentHTML('beforeend', '{shown}')"
    page.write_text(
        "<!doctype html><html><body><nav><button>Candidatures</button></nav>"
        "<button>À finaliser 2</button><ul>"
        # The first row has no such action: its menu is not the one to open.
        + menu.format("<button>Trace</button>")
        + menu.format(f'<button onclick="{opens}">{action}</button>')
        + "</ul></body></html>",
        encoding="utf-8",
    )
    out = tmp_path / f"{screen}.png"

    screenshot.capture_screen(screen, out, base=page.as_uri(), timeout_ms=2000)

    assert _png_size(out.read_bytes())[0] == 1280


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


ROUND_SCREENS = ("rounds", "debrief", "training")


@pytest.mark.parametrize(
    ("files", "want"),
    [
        (["Rounds"], "rounds"),
        (["RoundForm"], "rounds"),
        (["PrepSheet"], "rounds"),
        (["Debrief"], "debrief"),
        (["Debrief", "Rounds"], "rounds"),
        (["Training"], "training"),
        (["TrainingAttempt"], "training"),
    ],
)
def test_a_pr_of_the_interview_rounds_gets_their_screen(files: list[str], want: str):
    changed = [f"frontend/src/sent/{name}.tsx" for name in files]
    assert screenshot.screen_from_files(changed) == want


def test_the_round_screens_are_listed_in_the_issue_template():
    template = (ROOT / ".github" / "ISSUE_TEMPLATE" / "task.md").read_text()
    assert ", ".join(ROUND_SCREENS) in template
    for screen in ROUND_SCREENS:
        assert screenshot.screen_from_issue(f"## Screen\n{screen}\n") == screen


# The applications screen down to an open panel: each button shows what the next step waits for.
_ROUNDS_PAGE = """<!doctype html><html><body>
<nav><button>Candidatures</button></nav><button>À finaliser 1</button>
<button onclick="rows.hidden=false">En process 1</button>
<ul id=rows hidden>
<li>Autre offre <h3><button>Cariste</button></h3></li>
<li>Étape 1 sur 1 <h3><button onclick="panel.hidden=false">Magasinier</button></h3></li></ul>
<div id=panel role=tabpanel hidden>
<h4>Ce que cette étape vérifie</h4>
<button onclick="add('<h3>Ajouter une étape</h3>')">Ajouter une étape</button>
<button onclick="add('<h4>Ce que ça change pour la suite</h4>')">Fait</button>
<button onclick="training.hidden=false">Entraînement</button>
<div id=training hidden>
<button onclick="add('<h4>Ce qui marche</h4>')"><span data-done=true>.</span></button></div>
</div>
<script>const add = (html) => panel.insertAdjacentHTML('beforeend', html)</script>
</body></html>"""


@pytest.mark.parametrize(
    ("screen", "shown"),
    [
        ("rounds", "Ajouter une étape</h3>"),
        ("debrief", "Ce que ça change pour la suite"),
        ("training", "Ce qui marche"),
    ],
)
def test_a_round_screen_opens_the_panel_of_the_application_with_a_round(
    screen: str, shown: str, tmp_path: Path
):
    page, broken = tmp_path / "page.html", tmp_path / "broken.html"
    page.write_text(_ROUNDS_PAGE, encoding="utf-8")
    broken.write_text(_ROUNDS_PAGE.replace(shown, "Autre"), encoding="utf-8")
    out, none = tmp_path / f"{screen}.png", tmp_path / "none.png"

    screenshot.capture_screen(screen, out, base=page.as_uri(), timeout_ms=3000)

    assert _png_size(out.read_bytes())[0] == 1280
    with pytest.raises(screenshot.ScreenshotError, match=screen):
        screenshot.capture_screen(screen, none, base=broken.as_uri(), timeout_ms=500)
    assert not none.exists()


@pytest.mark.skipif(not (ROOT / "frontend" / "dist").is_dir(), reason="needs the built frontend")
def test_each_round_screen_of_the_demo_is_not_its_applications_list(tmp_path: Path):
    shots: set[bytes] = set()
    for screen in ("applications", *ROUND_SCREENS):
        out = tmp_path / f"{screen}.png"
        screenshot.capture_screen(screen, out)
        shots.add(out.read_bytes())
    assert len(shots) == len(ROUND_SCREENS) + 1


# Components of frontend/src/sent that need no screen of their own.
NO_SCREEN: frozenset[str] = frozenset()


def _without_screen(names: list[str]) -> list[str]:
    return [
        name
        for name in names
        if name not in NO_SCREEN
        and screenshot.screen_from_files([f"frontend/src/sent/{name}"]) == screenshot.DEFAULT_SCREEN
    ]


def test_every_component_of_the_sent_panel_has_a_screen():
    files = (ROOT / "frontend" / "src" / "sent").rglob("*.tsx")
    names = [path.name for path in files if not path.name.endswith(".test.tsx")]
    assert names and _without_screen(names) == []
    assert _without_screen(["NewPanel.tsx"]) == ["NewPanel.tsx"]


PANEL_SCREENS = ("panel", "panel-cv", "panel-infos", "panel-answer")


def _panel_root(root: Path, file: str, old: str, new: str) -> Path:
    """A copy of the extension under root, old replaced by new in one of its files."""
    shutil.copytree(ROOT / "extension", root / "extension")
    changed = root / "extension" / file
    text = changed.read_text(encoding="utf-8")
    assert old in text, (file, old)
    changed.write_text(text.replace(old, new), encoding="utf-8")
    return root


def test_each_side_panel_screen_is_listed_and_writes_its_own_356px_png(tmp_path: Path):
    template = (ROOT / ".github" / "ISSUE_TEMPLATE" / "task.md").read_text()
    assert ", ".join(PANEL_SCREENS) in template
    shots: set[bytes] = set()
    for screen in PANEL_SCREENS:
        assert screen in screenshot.SCREENS
        assert screenshot.screen_from_issue(f"## Screen\n{screen}\n") == screen
        out = tmp_path / f"{screen}.png"
        assert screenshot.main([screen, str(out)]) == 0
        assert _png_size(out.read_bytes())[0] == 356
        shots.add(out.read_bytes())
    assert len(shots) == len(PANEL_SCREENS)


@pytest.mark.parametrize(
    ("screen", "shown"),
    [
        (
            "panel",
            [
                "6 champs remplis · 1 pour toi",
                "Obligatoire · vide dans la page",
                "Dans la page",
                "Modifiée dans la page",
                "CV · joint",
                "Lettre",
            ],
        ),
        (
            "panel-cv",
            [
                "adapté à l'offre",
                "Titre · repris de l'offre",
                "Intro · adaptée à l'offre",
                "Python, Airflow, SQL",
                "Pipeline de nuit ramené de 6 heures à 40 minutes.",
            ],
        ),
        ("panel-infos", ["Contact", "jeanne.dupont@example.org", "Candidature", "Prétentions"]),
        ("panel-answer", ["Plus court", "Identique à la page", "Retenir pour la suite"]),
    ],
)
def test_the_side_panel_shows_the_fictional_application_and_reads_its_form(
    screen: str, shown: list[str]
):
    def missing(browser: Browser) -> list[str]:
        page = browser.new_page()
        try:
            panel_screen.open_panel(page, ROOT, screen)
            return [text for text in shown if not page.get_by_text(text, exact=True).count()]
        finally:
            page.close()

    assert run_in_chromium(missing) == []


def test_a_side_panel_that_raises_a_page_error_fails_naming_the_screen_and_writes_no_png(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
):
    # The panel still draws its screen: only the error tells.
    root = _panel_root(
        tmp_path, "panel.js", "const POLL_MS", 'Promise.reject(new Error("boom"));\nconst POLL_MS'
    )
    for screen in PANEL_SCREENS:
        out = tmp_path / f"{screen}.png"
        assert screenshot.main([screen, str(out), "--root", str(root)]) == 1
        said = capsys.readouterr().err
        assert f"'{screen}'" in said and "boom" in said
        assert not out.exists()


@pytest.mark.parametrize(
    ("screen", "file", "old"),
    [
        ("panel", "locales/fr.js", '"Pour toi"'),
        ("panel-cv", "locales/fr.js", '"Ce qui a changé pour cette offre"'),
        ("panel-infos", "locales/fr.js", '"Contact"'),
        ("panel-answer", "locales/fr.js", '"Identique à la page"'),
    ],
)
def test_a_side_panel_whose_screen_does_not_show_fails_naming_it_and_writes_no_png(
    tmp_path: Path, screen: str, file: str, old: str
):
    root = _panel_root(tmp_path, file, old, '"Autre"')
    out = tmp_path / "out.png"
    with pytest.raises(screenshot.ScreenshotError) as failed:
        screenshot.capture_screen(screen, out, root=root, timeout_ms=3000)
    assert f"screen '{screen}'" in str(failed.value)
    assert old.strip('"') in str(failed.value)  # what it waited for, not an earlier step
    assert not out.exists()


def test_the_side_panel_gets_its_files_and_any_other_request_is_refused(tmp_path: Path):
    # The panel starts only once these requests went as expected.
    asks = """
    const api = "http://127.0.0.1:8000/api";
    const went = (url, init) => fetch(url, init).then((reply) => reply.ok, () => "refused");
    const seen = await Promise.all([
      went(`${api}/applications/42/files/cv`), went(`${api}/applications/42/files/cover_letter`),
      went(`${api}/offers`), went(`${api}/applications/42/draft`, { method: "POST" }),
      went("https://jobs.example.org/"),
    ]);
    if (seen.join() !== "true,true,refused,refused,refused") throw new Error(seen.join());
    const POLL_MS"""
    root = _panel_root(tmp_path, "panel.js", "const POLL_MS", asks)
    screenshot.capture_screen("panel", tmp_path / "out.png", root=root, timeout_ms=5000)


def test_the_side_panels_replies_have_the_keys_applai_answers():
    status, draft, infos = (
        panel_screen.REPLIES[path]
        for path in (
            "/api/browser/copilot",
            "/api/applications/42/draft",
            "/api/browser/copilot/42/infos",
        )
    )
    assert set(status) <= set(Status.model_fields)
    assert set(draft) <= set(Draft.model_fields)
    for file in status["files"]:
        File.model_validate(file)
    for answer in draft["answers"]:
        assert set(answer) <= set(Answer.model_fields)
    for change in draft["cv_changes"]:
        assert set(change) <= set(CvChangeView.model_fields)
    for row in infos:
        Info.model_validate(row)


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
