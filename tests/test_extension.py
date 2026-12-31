"""The extension's own tests, in JavaScript, run by Node's test runner: no npm package needed."""

import json
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from applai.texts.capture import ATS_HOSTS, BOARD_HOSTS


def test_the_extensions_loop_passes_its_tests():
    node = shutil.which("node")
    assert node, "Node is needed to test the extension: install it (CI's runners have it)."
    extension = Path(__file__).parents[1] / "extension"
    tests = [
        "background.test.js",
        "code_fill.test.js",
        "background/connection.test.js",
        "background/copilot_edits.test.js",
        "background/notifications.test.js",
        "background/reads.test.js",
        "background/scan_reads.test.js",
        "background/send_lock.test.js",
        "background/sends.test.js",
        "background/sessions.test.js",
        "background/tabs.test.js",
    ]
    run = subprocess.run([node, "--test", *tests], cwd=extension,
                         capture_output=True, text=True, check=False, timeout=60)  # fmt: skip
    assert run.returncode == 0, run.stdout + run.stderr


def test_the_extension_may_read_a_form_on_every_ats_the_finder_knows():
    manifest = json.loads((Path(__file__).parents[1] / "extension/manifest.json").read_text())

    allowed = {f"https://*.{host}/*" for host in ATS_HOSTS + BOARD_HOSTS}
    assert allowed <= set(manifest["host_permissions"])
    # No tabs, cookies or debugger. storage: a click's unreported result survives a restart.
    # tabGroups: the tabs the extension uses are grouped as "ApplAI". sidePanel: the answers' panel.
    # contextMenus: « applAI : rédiger la réponse » on a box of the page. notifications: the good
    # offers just found.
    perms = ["alarms", "contextMenus", "notifications", "scripting", "sidePanel", "storage"]
    assert manifest["permissions"] == [*perms, "tabGroups"]


def test_the_extension_may_read_a_form_a_board_hosts_itself():
    manifest = json.loads((Path(__file__).parents[1] / "extension/manifest.json").read_text())
    patterns = [p for p in manifest["host_permissions"] if p.startswith("https://*.")]
    hosts = {pattern.removeprefix("https://*.").removesuffix("/*") for pattern in patterns}
    forms = ["https://www.hellowork.com/fr-fr/emplois/00000000.html"]

    for form in forms:
        host = urlsplit(form).hostname or ""
        assert any(f".{host}".endswith(f".{allowed}") for allowed in hosts), form
        assert any(host == board or host.endswith(f".{board}") for board in BOARD_HOSTS), form


def test_the_extensions_window_and_panel_are_declared_and_reach_no_site_but_applai():
    extension = Path(__file__).parents[1] / "extension"
    manifest = json.loads((extension / "manifest.json").read_text())
    window, panel = manifest["action"]["default_popup"], manifest["side_panel"]["default_path"]

    names = (window, "popup.js", "popup.css", "figtree.css", panel, "panel.js", "panel.css")
    sources = [(extension / name).read_text() for name in names]
    assert (window, panel) == ("popup.html", "panel.html")
    assert 'src="popup.js"' in sources[0] and 'href="figtree.css"' in sources[0]
    assert 'src="panel.js"' in sources[4] and 'href="panel.css"' in sources[4]
    assert manifest["minimum_chrome_version"] == "116"  # chrome.sidePanel.open
    urls = {url for text in sources for url in re.findall(r"https?://[^\s\"'`)<>]+", text)}
    assert urls <= {"http://127.0.0.1:8000"}, urls  # no CDN, no font from the web
