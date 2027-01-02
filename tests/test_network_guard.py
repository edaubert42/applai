"""The guard of tests/conftest.py: a test that reaches the real network fails and names where."""

import socket
from pathlib import Path
from threading import Thread

import httpx2
import pytest
import uvicorn
from company_web import PUBLIC, SITE, Web
from playwright.sync_api import sync_playwright

from applai.app import create_app

pytest_plugins = ["pytester"]

# Run by a pytest of their own, with tests/conftest.py: each passes, then the guard fails it.
PROBES = """
import socket

from fastapi.testclient import TestClient

from applai.agents import AgentRunner, FakeBackend
from applai.app import create_app
from applai.watch.details import watch_client
from applai.watch.scan import Watch

URL = "https://jobs.example.org/offre-1"


def read_an_offer(data_dir):
    watch = Watch(http=watch_client(), runner=AgentRunner(FakeBackend([])), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        app.state.scanner.wait()
        assert client.post("/api/offers", json={"url": URL}).status_code == 201
        client.post("/api/scan")
        app.state.scanner.wait()
        assert client.get("/api/scan").json()["last_scan"]["finished_at"]


def test_the_app_reads_a_page(profiled_dir):
    read_an_offer(profiled_dir)


def test_a_test_that_undoes_its_patches_stays_guarded(profiled_dir, monkeypatch):
    monkeypatch.undo()
    read_an_offer(profiled_dir)


def test_connects_by_address():
    with socket.socket() as out:
        try:
            out.connect(("192.0.2.1", 443))
        except OSError:
            pass
    with socket.socket() as out:
        try:
            out.connect_ex(("192.0.2.2", 443))
        except OSError:
            pass
"""


def test_a_test_that_reaches_past_this_machine_fails_and_names_the_address(
    pytester: pytest.Pytester, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).parent))
    pytester.makepyfile(PROBES)

    result = pytester.runpytest_subprocess("-p", "conftest")

    # Each probe's own asserts pass: the app caught the refusal.
    result.assert_outcomes(passed=3, errors=3)
    failures = [line for line in result.outlines if "Failed: the test reached" in line][:3]
    assert "jobs.example.org" in failures[0] and "jobs.example.org" in failures[1]
    assert "192.0.2.1" in failures[2] and "192.0.2.2" in failures[2]


def test_the_real_app_and_a_browser_on_this_machine_are_let_through(data_dir: Path):
    app = create_app(data_dir, frontend_dir=data_dir / "no-frontend")
    with socket.socket() as listening:
        listening.bind(("127.0.0.1", 0))
        listening.listen()  # a request sent before the server is up waits for it
        port = listening.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        thread = Thread(target=server.run, kwargs={"sockets": [listening]})
        thread.start()
        try:
            for host in ("127.0.0.1", "localhost"):
                url = f"http://{host}:{port}/api/health"
                answer = httpx2.get(url, trust_env=False, timeout=30)
                assert answer.status_code == 200
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                page = browser.new_page()
                reached = page.goto(f"http://127.0.0.1:{port}/api/health")
                assert reached and reached.ok
                browser.close()
        finally:
            server.should_exit = True
            thread.join()


def test_the_fictional_hosts_of_the_faked_web_still_resolve(monkeypatch: pytest.MonkeyPatch):
    web = Web(monkeypatch)
    web.pages[f"{SITE}/clients"] = "<p>Un projet client.</p>"

    found = socket.getaddrinfo("www.pivoine.example.org", 443)
    with httpx2.Client() as http:
        page = http.get(f"{SITE}/clients")

    assert [entry[4][0] for entry in found] == [PUBLIC]
    assert page.text == "<p>Un projet client.</p>"
