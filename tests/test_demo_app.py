"""applai demo: the public demo, served on the fictional candidate, with replayed agents."""

import json
import os
import shutil
import socket
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx2
import pytest
import uvicorn
import yaml
from conftest import build_once  # type: ignore[import-not-found]
from fastapi import FastAPI
from fastapi.testclient import TestClient
from markupsafe import escape
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai import agents, cli
from applai.app import create_app
from applai.backends import claude_cli
from applai.backends import replay as replay_backend
from applai.bench.triage import DEMO_DIR
from applai.database import open_database
from applai.demo import demo, demo_fill
from applai.models import Application, Label, Offer
from applai.watch.scan import Watch

ENV = {
    "APPLAI_NOTION_TOKEN": "secret-notion-token",
    "APPLAI_MS_CLIENT_ID": "00000000-0000-0000-0000-000000000000",
    "APPLAI_LINKEDIN_MCP": "linkedin-mcp --serve",
    "APPLAI_BACKUP_DIR": "",  # set to a real directory below
}


def _files(directory: Path) -> dict[str, int]:
    return {str(path): path.stat().st_mtime_ns for path in directory.rglob("*")}


_DEFAULT_RECORDINGS = demo.RECORDINGS
_DEFAULT_FILLS = demo_fill.FILLS


@pytest.fixture(scope="session")
def demo_snapshot(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, Path, list[str]]:
    """Build the real demo database and candidate copy once across all xdist workers."""

    def _build(staging: Path) -> None:
        snap_db, snap_bak = staging / "db", staging / "bak"
        snap_db.mkdir()
        snap_bak.mkdir()
        data_dir = shutil.copytree(DEMO_DIR, snap_db / "candidate")
        recordings = replay_backend.read_recordings(_DEFAULT_RECORDINGS)
        database = open_database(snap_db, snap_bak)
        try:
            replay = agents.AgentRunner(replay_backend.ReplayBackend(recordings, max_wait_s=0))
            failures = demo.run_demo(replay, database, data_dir)
        finally:
            database.dispose()
        with closing(sqlite3.connect(snap_db / "applai.db")) as connection:
            connection.execute("PRAGMA journal_mode = DELETE")
        (staging / "failures.json").write_text(json.dumps(failures), encoding="utf-8")

    snap = build_once(tmp_path_factory, "demo_snapshot", _build)
    failures: list[str] = json.loads((snap / "failures.json").read_text(encoding="utf-8"))
    return snap / "db" / "applai.db", snap / "db" / "candidate", failures


@pytest.fixture(autouse=True)
def fast_demo_app(
    demo_snapshot: tuple[Path, Path, list[str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Seed demo_app() from the real snapshot when recordings and fills are untouched."""
    real_demo_app = demo.demo_app
    snap_db_file, snap_data, snap_failures = demo_snapshot

    def _seeded_demo_app(
        database_dir: Path, backup_dir: Path, public_host: str | None = None
    ) -> tuple[FastAPI, list[str]]:
        if demo.RECORDINGS != _DEFAULT_RECORDINGS or demo_fill.FILLS != _DEFAULT_FILLS:
            return real_demo_app(database_dir, backup_dir, public_host)
        data_dir = shutil.copytree(snap_data, database_dir / "candidate")
        shutil.copy2(snap_db_file, database_dir / "applai.db")
        recordings = replay_backend.read_recordings(demo.RECORDINGS)
        watch = Watch(
            http=httpx2.Client(
                transport=httpx2.MockTransport(demo._refuse)  # pyright: ignore[reportPrivateUsage]
            ),
            runner=agents.AgentRunner(replay_backend.ReplayBackend(recordings)),
            ms_client_id=None,
        )
        app = create_app(
            data_dir,
            watch=watch,
            database_dir=database_dir,
            backup_dir=backup_dir,
            demo=True,
            public_host=public_host,
        )
        return app, list(snap_failures)

    monkeypatch.setattr(demo, "demo_app", _seeded_demo_app)


@pytest.fixture
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """No claude on the PATH, the real backend never built, the real services named, and
    every connection out recorded and refused."""
    path = tmp_path / "bin"
    path.mkdir()
    monkeypatch.setenv("PATH", str(path))
    for name, value in ENV.items():
        monkeypatch.setenv(name, value or str(tmp_path / "real-backups"))
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path / "real-data"))

    def no_claude(*_: object, **__: object) -> None:
        raise AssertionError("the demo built the real backend")

    monkeypatch.setattr(claude_cli.ClaudeCLI, "__init__", no_claude)
    connections: list[object] = []

    def refuse(_: socket.socket, address: object) -> None:
        connections.append(address)
        raise OSError("a test reaches no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    return connections


def _run_demo(
    monkeypatch: pytest.MonkeyPatch,
    visit: Callable[[TestClient], Any],
    address: tuple[str, int] = ("127.0.0.1", 8000),
    base_url: str = "http://127.0.0.1",
) -> Any:
    """Run `applai demo`, check it would listen on address, and visit its app at base_url
    instead of serving it; what the visit returns."""
    seen: list[Any] = []

    def serve(server: uvicorn.Server) -> None:
        assert (server.config.host, server.config.port) == address
        app: FastAPI = server.config.app  # pyright: ignore[reportAssignmentType]
        with TestClient(app, base_url=base_url) as client:
            seen.append(visit(client))

    monkeypatch.setattr(uvicorn.Server, "run", serve)
    cli.main(["demo"])
    assert len(seen) == 1, "applai demo served nothing"
    return seen[0]


def _rows(board: dict[str, list[dict[str, Any]]]) -> dict[str, list[tuple[Any, ...]]]:
    return {group: sorted((r["id"], r["title"], r["state"]) for r in rows)
            for group, rows in board.items()}  # fmt: skip


def test_applai_demo_serves_the_demo_candidate_and_reaches_no_real_service(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    before = _files(DEMO_DIR)

    def visit(client: TestClient) -> dict[str, Any]:
        assert os.environ["APPLAI_DATA_DIR"] == str(DEMO_DIR)
        assert not {"APPLAI_NOTION_TOKEN", "APPLAI_MS_CLIENT_ID", "APPLAI_LINKEDIN_MCP",
                    "APPLAI_BACKUP_DIR"} & set(os.environ)  # fmt: skip
        assert client.get("/api/health").json()["demo"] is True
        app: FastAPI = client.app  # pyright: ignore[reportAssignmentType]
        database = Path(str(app.state.engine.url.database))
        # A visitor accepts an offer: its form is looked for, through no network.
        offer = client.get("/api/review", params={"view": "screened_out"}).json()[0]
        decided = client.post(f"/api/offers/{offer['id']}/decision",
                              json={"decision": "interested"})  # fmt: skip
        assert decided.status_code == 201
        board = client.get("/api/applications").json()
        accepted = next(r for r in board["in_progress"] if r["offer_id"] == offer["id"])
        assert accepted["state"] == "created" and accepted["form_url_error"]
        return {"database": database, "health": client.get("/api/health").status_code}

    seen = _run_demo(monkeypatch, visit)

    assert seen["health"] == 200
    assert not seen["database"].is_relative_to(DEMO_DIR)
    assert not seen["database"].exists()  # the temporary directory went with the demo
    assert isolated == []
    assert _files(DEMO_DIR) == before  # demo/candidate is only read


def test_applai_serve_never_runs_in_demo_mode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(DEMO_DIR))

    served: FastAPI = cli.server().config.app  # pyright: ignore[reportAssignmentType]
    assert served.state.demo is False
    with TestClient(create_app(tmp_path), base_url="http://127.0.0.1") as client:
        assert client.get("/api/health").json()["demo"] is False


PUBLIC = "applai-demo.example.org"  # the name Railway gives the hosted demo


def test_the_hosted_demo_listens_on_port_and_answers_its_public_host_over_https_only(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    monkeypatch.setenv("PORT", "8123")
    monkeypatch.setenv("RAILWAY_PUBLIC_DOMAIN", PUBLIC)

    def visit(client: TestClient) -> tuple[Any, ...]:
        def add(origin: str, url: str) -> int:
            offer = client.post("/api/offers", json={"url": url}, headers={"Origin": origin})
            return offer.status_code

        own = add(f"https://{PUBLIC}", "https://jobs.example.org/offre-1")
        foreign = [add(origin, "https://jobs.example.org/offre-2")
                   for origin in ("https://evil.example.org", f"http://{PUBLIC}")]  # fmt: skip
        added = [o["url"] for o in client.get("/api/offers", params={"state": "new"}).json()]
        other_host = client.get("/api/applications", headers={"Host": "evil.example.org"})
        board = client.get("/api/applications").json()
        return own, foreign, added, other_host.status_code, board

    own, foreign, added, other_host, board = _run_demo(
        monkeypatch, visit, address=("0.0.0.0", 8123), base_url=f"https://{PUBLIC}"
    )

    assert own == 201
    assert foreign == [403, 403]
    assert added == ["https://jobs.example.org/offre-1"]  # a refused write adds nothing
    assert other_host == 400
    assert board["waiting"]
    assert isolated == []


@pytest.mark.parametrize("port", ["huit-mille", "0", "70000"])
def test_the_demo_with_an_invalid_port_stops_and_names_port(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object], port: str
):
    monkeypatch.setenv("PORT", port)

    def serve(_: uvicorn.Server) -> None:
        pytest.fail("the demo served")

    monkeypatch.setattr(uvicorn.Server, "run", serve)

    with pytest.raises(SystemExit, match="PORT"):
        cli.main(["demo"])


def test_the_board_has_a_sent_application_with_every_stage_in_its_trace(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> dict[str, Any]:
        board = client.get("/api/applications").json()
        # Keep the newest row per state (the demo's own, sorted above the backdated history).
        traces: dict[str, Any] = {}
        for name, group in board.items():
            # The trained-on application is from the history: it ran none of these stages.
            for row in group:
                if name != "interviews" and row["state"] not in traces:
                    traces[row["state"]] = client.get(f"/api/applications/{row['id']}/trace").json()
        return {"board": board, "traces": traces}

    seen = _run_demo(monkeypatch, visit)

    board, traces = seen["board"], seen["traces"]
    # A reviewed application waits for the candidate's final validation.
    assert sorted(row["state"] for row in board["waiting"]) == ["drafted", "reviewed", "reviewed"]
    assert board["in_progress"] == []
    assert [row["state"] for row in board["interviews"]] == ["sent"]  # trained on
    assert {row["state"] for row in board["sent"]} == {"sent"} and len(board["sent"]) > 1
    assert {row["state"] for row in board["dropped"]} == {"dropped"} and len(board["dropped"]) > 1
    drafted = ["triage", "drafting", "drafting_judge", "cv_tailoring"]
    answers = ["accepted", "answers_checked"]
    stages = {
        "drafted": (drafted, ["accepted"]),
        "reviewed": ([*drafted, "review"], answers),
        "sent": ([*drafted, "review"], [*answers, "form_checked", "validated", "sent"]),
        "dropped": (drafted, ["accepted", "dropped"]),
    }
    for state, (runs, gates) in stages.items():
        steps = traces[state]["steps"]
        assert [s["agent"] for s in steps if s["kind"] == "run"] == runs, state
        assert {s["outcome"] for s in steps if s["kind"] == "run"} == {"ok"}, state
        assert [s["to_state"] for s in steps if s["kind"] == "gate"] == gates, state
    sent = board["sent"][0]
    assert sent["form_url"] == f"/demo/forms/{sent['id']}"
    assert isolated == []


def test_the_demo_serves_the_four_levels_of_insights(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    response = _run_demo(monkeypatch, lambda client: client.get("/api/control"))

    assert response.status_code == 200
    body = response.json()
    levels = {level["level"]: level["status"] for level in body["levels"]}
    assert levels == {
        "offer": "autonomy", "answers": "you_check", "form": "not_enough",
        "application": "not_enough",
    }  # fmt: skip
    assert body["decline_reasons"] and body["answer_changes"]
    assert isolated == []


def test_the_demo_costs_are_those_recorded_with_its_replayed_runs(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> dict[str, Any]:
        board = client.get("/api/applications").json()
        rows = [row for group in board.values() for row in group]
        traces = [client.get(f"/api/applications/{row['id']}/trace").json() for row in rows]
        drafted = [
            t
            for t in traces
            if any(s["kind"] == "run" and s["agent"] == "drafting" for s in t["steps"])
        ]
        return {"costs": client.get("/api/costs").json(), "drafted": drafted,
                "sent": len(board["interviews"]) + len(board["sent"])}  # fmt: skip

    seen = _run_demo(monkeypatch, visit)

    costs = seen["costs"]
    assert seen["drafted"]
    assert costs["applications_prepared"] == len(seen["drafted"])
    assert costs["applications_sent"] == seen["sent"]
    assert costs["offers_read"] >= costs["applications_prepared"]
    assert costs["total_cost_usd"] >= sum(t["total_cost_usd"] for t in seen["drafted"]) > 0
    assert costs["agents"][0]["agent"] == "drafting"  # Opus: the most expensive
    assert isolated == []


def test_the_offers_after_the_first_ten_wait_for_the_visitor_two_set_aside_for_later(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> dict[str, list[str]]:
        views = ("to_review", "later")
        return {view: sorted(card["company"] for card in
                             client.get("/api/review", params={"view": view}).json())
                for view in views}  # fmt: skip

    views = _run_demo(monkeypatch, visit)

    names = sorted(demo.OFFERS.glob("*.yaml"))[demo.DECIDED :]
    assert len(views["to_review"]) >= 8 and len(views["later"]) == demo.LATER
    waiting = sorted(views["to_review"] + views["later"])
    assert waiting == sorted(yaml.safe_load(p.read_text())["company"] for p in names)
    assert isolated == []


def test_the_cards_show_the_glassdoor_rating_of_every_company_but_the_unrated_one(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> dict[str, Any]:
        return {card["company"]: card["glassdoor"] for view in ("to_review", "later")
                for card in client.get("/api/review", params={"view": view}).json()}  # fmt: skip

    cards = _run_demo(monkeypatch, visit)

    assert cards[demo.UNRATED] is None
    rated = [rating for company, rating in cards.items() if company != demo.UNRATED]
    assert rated and all(r and r["url"].startswith("https://www.example.org/") for r in rated)
    assert len({r["rating"] for r in rated}) >= 3
    assert isolated == []


def test_the_demo_opens_with_the_search_that_found_its_offers_and_a_visitor_can_search_again(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    status = _run_demo(monkeypatch, lambda client: client.get("/api/scan").json())

    last = status["last_scan"]
    assert last["finished_at"] and last["errors"] == [] and not last["by_hand"]
    assert last["new_offers"] == len(list(demo.OFFERS.glob("*.yaml")))
    assert status["manual_scan_in_s"] is None  # no cooldown: the search button works at once
    assert isolated == []


def _drafted(client: TestClient) -> dict[str, Any]:
    """The board's application whose texts wait for the candidate (« vérifier les textes »)."""
    waiting = client.get("/api/applications").json()["waiting"]
    return next(row for row in waiting if row["state"] == "drafted")


def _validated(client: TestClient) -> int:
    """Take a reviewed application of the board through the form and final validation gates."""
    waiting = client.get("/api/applications").json()["waiting"]
    application_id = next(row["id"] for row in waiting if row["state"] == "reviewed")
    for gate in ("form-checked", "validate"):
        assert client.post(f"/api/applications/{application_id}/{gate}").status_code == 204
    return application_id


def test_sending_answers_403_in_demo_mode_and_the_application_does_not_move(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> list[tuple[str, int, str]]:
        app: FastAPI = client.app  # pyright: ignore[reportAssignmentType]
        before = client.get("/api/applications").json()
        sent_before = before["interviews"] + before["sent"]
        application_id = _validated(client)
        answers = [
            ("authorize-send", client.post(f"/api/applications/{application_id}/authorize-send")),
            ("validate-and-authorize", client.post(
                f"/api/applications/{application_id}/validate-and-authorize",
                json={"state": "validated"},
            )),
            ("sent", client.post(f"/api/applications/{application_id}/sent")),
            ("sent outside", client.post(f"/api/applications/{application_id}/sent-outside")),
            ("sends", client.get("/api/browser/sends")),
            ("send done", client.post(f"/api/browser/sends/{application_id}")),
            ("send failed", client.post(
                f"/api/browser/sends/{application_id}/failure", json={"reason": "captcha"}
            )),
        ]  # fmt: skip
        offer = client.get("/api/review", params={"view": "screened_out"}).json()[0]
        already = {"decision": "not_interested", "reasons": ["already_applied"]}
        answers.append(
            ("already applied", client.post(f"/api/offers/{offer['id']}/decision", json=already))
        )
        with Session(app.state.engine) as session:
            application = session.get_one(Application, application_id)
            assert (application.state, application.send_authorized_at) == ("validated", None)
            sent = list(
                session.scalars(select(Label.application_id).where(Label.decision == "sent"))
            )
            assert set(sent) == {row["id"] for row in sent_before}
            assert len(sent) == len(sent_before)
            assert session.scalars(select(Label).where(Label.offer_id == offer["id"])).all() == []
        after = client.get("/api/applications").json()
        assert after["interviews"] + after["sent"] == sent_before
        assert client.get("/api/review", params={"view": "screened_out"}).json()[0] == offer
        return [(name, a.status_code, a.json()["detail"]) for name, a in answers]

    answers = _run_demo(monkeypatch, visit)

    assert [(name, code) for name, code, _ in answers] == [
        ("authorize-send", 403), ("validate-and-authorize", 403), ("sent", 403),
        ("sent outside", 403), ("sends", 403), ("send done", 403), ("send failed", 403),
        ("already applied", 403),
    ]  # fmt: skip
    assert {detail for _, _, detail in answers} == {"Refused: nothing is sent in the demo."}


def test_restarting_gives_the_same_data_back_whatever_a_visitor_changed(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def change(client: TestClient) -> dict[str, Any]:
        board = client.get("/api/applications").json()
        waiting = _drafted(client)["id"]
        dropped = client.post(f"/api/applications/{waiting}/drop", json={"reasons": ["salary"]})
        assert dropped.status_code == 204
        assert waiting in [row["id"] for row in client.get("/api/applications").json()["dropped"]]
        return board

    first = _run_demo(monkeypatch, change)
    again = _run_demo(monkeypatch, lambda client: client.get("/api/applications").json())

    assert _rows(again) == _rows(first)


def test_a_visitors_run_with_no_recording_shows_as_an_error_and_the_answer_stays_rejected(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> list[Any]:
        waiting = _drafted(client)["id"]
        answer = client.get(f"/api/applications/{waiting}/draft").json()["answers"][0]["id"]
        reject = {"decision": "reject", "reason": "Trop long."}
        tries = [client.post(f"/api/applications/{waiting}/draft/{answer}", json=reject)
                 for _ in range(2)]  # fmt: skip
        draft = client.get(f"/api/applications/{waiting}/draft").json()
        steps = client.get(f"/api/applications/{waiting}/trace").json()["steps"]
        return [[t.status_code for t in tries], draft, steps]

    codes, draft, steps = _run_demo(monkeypatch, visit)

    assert codes == [502, 502]
    assert draft["state"] == "drafted"
    assert draft["answers"][0]["status"] == "rejected"
    runs = [(s["agent"], s["outcome"]) for s in steps if s["kind"] == "run"]
    assert runs[-2:] == [("drafting", "no_recording"), ("drafting", "no_recording")]
    assert isolated == []


def test_a_stale_recording_is_printed_at_start_and_the_demo_still_serves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
    isolated: list[object],
):  # fmt: skip
    monkeypatch.setattr(demo, "RECORDINGS", tmp_path / "missing.json")

    board = _run_demo(monkeypatch, lambda client: client.get("/api/applications").json())

    assert "Failed: 01-data-engineer-lyon: agent triage failed: no_recording" in (
        capsys.readouterr().out
    )
    assert board["waiting"] == [] and board["in_progress"] == []  # no demo offer moved past triage
    assert all("/demo/history/" in r["url"] for r in board["sent"] + board["dropped"])
    assert isolated == []


def _check(client: TestClient, application_id: int) -> int:
    """Accept every answer and CV change as drafted, then close the answers gate."""
    url = f"/api/applications/{application_id}"
    draft = client.get(f"{url}/draft").json()
    for answer in draft["answers"]:
        client.post(f"{url}/draft/{answer['id']}", json={"decision": "accept"})
    for change in draft["cv_changes"]:
        client.post(f"{url}/cv/changes/{change['id']}", json={"decision": "accept"})
    return client.post(f"{url}/answers-checked").status_code


def test_a_checked_application_is_filled_as_recorded_reviewed_and_shown_in_final_validation(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> list[Any]:
        app: FastAPI = client.app  # pyright: ignore[reportAssignmentType]
        waiting = _drafted(client)["id"]
        url = f"/api/applications/{waiting}"
        assert _check(client, waiting) == 204
        with Session(app.state.engine) as session:
            application = session.get_one(Application, waiting)
            filled = [application.state, application.filled_fields, application.fill_plan]
        steps = client.get(f"{url}/trace").json()["steps"]
        shown = [client.get(f"{url}/review").json(), client.get(f"{url}/screenshot").content]
        return [*filled, [s["agent"] for s in steps if s["kind"] == "run"], *shown]

    state, filled, plan, runs, review, screenshot = _run_demo(monkeypatch, visit)

    assert state == "reviewed"
    assert runs[-1] == "review"
    assert review["problems"] is not None and review["review_error"] is None
    recorded = demo_fill.FILLS / demo_fill.fill_key(plan)
    assert filled == json.loads(recorded.with_suffix(".json").read_text())
    assert screenshot == recorded.with_suffix(".png").read_bytes()
    assert (review["has_screenshot"], review["fill_error"]) == (True, None)
    values = {field["label"]: field["value"] for field in review["fields"]}
    assert (values["Prénom"], values["E-mail"]) == ("Jeanne", "jeanne.dupont@example.org")
    assert all(field["value"] and not field["unfilled"] for field in review["fields"])
    assert isolated == []


def test_the_demo_serves_each_applications_form_at_its_form_url(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> list[Any]:
        waiting = _drafted(client)
        form = client.get(waiting["form_url"])
        app: FastAPI = client.app  # pyright: ignore[reportAssignmentType]
        with Session(app.state.engine) as session:
            fields = session.get_one(Application, waiting["id"]).form_fields or []
        return [waiting, form.status_code, form.text, fields, client.get("/demo/forms/999")]

    waiting, status, html, fields, unknown = _run_demo(monkeypatch, visit)

    assert waiting["form_url"] == f"/demo/forms/{waiting['id']}"
    assert status == 200
    assert [field["label"] for field in fields][-4:] == ["Prénom", "Nom", "E-mail", "Téléphone"]
    for index, field in enumerate(fields):
        assert f'<label for="field-{index}">{escape(field["label"])}</label>' in html
    assert '<button type="submit">' in html and 'onsubmit="return false"' in html
    assert unknown.status_code == 404


def test_the_demo_form_looks_like_its_companys_careers_page(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    def visit(client: TestClient) -> list[Any]:
        waiting = _drafted(client)
        app: FastAPI = client.app  # pyright: ignore[reportAssignmentType]
        with Session(app.state.engine) as session:
            offer = session.get_one(Offer, session.get_one(Application, waiting["id"]).offer_id)
            known = [offer.company, offer.title, offer.contract]
        return [*known, client.get(waiting["form_url"]).text]

    company, title, contract, html = _run_demo(monkeypatch, visit)

    assert contract in ("cdi", "cdd")  # the demo's offers: the tag is CDI or CDD
    assert f'<span class="brand">{escape(company)}</span>' in html
    assert f"<h1>{escape(title)}</h1>" in html
    assert f"<span>{contract.upper()}</span>" in html


def test_a_plan_with_no_recorded_fill_shows_an_error_and_a_retry_fills_it_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    recorded = demo_fill.FILLS
    monkeypatch.setattr(demo_fill, "FILLS", tmp_path / "fills")

    def visit(client: TestClient) -> list[Any]:
        waiting = _drafted(client)["id"]
        url = f"/api/applications/{waiting}"
        _check(client, waiting)

        def shown() -> tuple[str, str | None]:  # on the board
            row = next(r for g in client.get("/api/applications").json().values() for r in g
                       if r["id"] == waiting)  # fmt: skip
            return row["state"], row["fill_error"]

        tries = [shown(), client.post(f"{url}/fill").status_code, shown()]
        shutil.copytree(recorded, tmp_path / "fills")
        tries += [client.post(f"{url}/fill").status_code, client.post(f"{url}/fill").status_code]
        return [*tries, shown()]

    failed, retried, unchanged, again, refused, filled = _run_demo(monkeypatch, visit)

    assert failed == unchanged == ("answers_checked", "no_recording")
    assert (retried, again, refused) == (202, 202, 409)  # filled once; another retry is refused
    assert filled == ("reviewed", None)  # filled, then reviewed as recorded
    assert isolated == []


def test_a_review_with_no_recording_shows_as_an_error_nothing_is_sent_and_a_retry_is_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, isolated: list[object],
    capsys: pytest.CaptureFixture[str],
):  # fmt: skip
    kept = {key: run for key, run in replay_backend.read_recordings(demo.RECORDINGS).items()
            if not key.startswith("review:")}  # fmt: skip
    replay_backend.write_recordings(tmp_path / "recordings.json", kept)
    monkeypatch.setattr(demo, "RECORDINGS", tmp_path / "recordings.json")

    def visit(client: TestClient) -> list[Any]:
        board = client.get("/api/applications").json()
        filled = board["in_progress"][0]["id"]
        retries = [client.post(f"/api/applications/{filled}/review").status_code for _ in range(2)]
        review = client.get(f"/api/applications/{filled}/review").json()
        steps = client.get(f"/api/applications/{filled}/trace").json()["steps"]
        return [board, retries, review, steps, client.get("/api/applications").json()]

    board, retries, review, steps, after = _run_demo(monkeypatch, visit)

    assert {row["state"] for row in board["in_progress"]} == {"filled"}
    assert all("/demo/history/" in r["url"] for r in board["sent"])
    assert len(board["in_progress"]) == 3
    assert "Failed: application " in capsys.readouterr().out
    assert retries == [202, 202]  # asking again is safe: it fails again, the same way
    assert (review["state"], review["problems"]) == ("filled", None)
    assert review["review_error"] == "agent review failed: no_recording"
    reviews = [s["outcome"] for s in steps if s["kind"] == "run" and s["agent"] == "review"]
    assert reviews == ["no_recording"] * 3  # the build's, then one for each retry
    assert after == board and isolated == []


def test_outside_demo_mode_filling_still_waits_for_the_extension(
    tmp_path: Path, isolated: list[object]
):
    recordings = replay_backend.read_recordings(demo.RECORDINGS)
    (tmp_path / "database").mkdir()
    database = open_database(tmp_path / "database", tmp_path / "backups")
    data_dir = shutil.copytree(DEMO_DIR, tmp_path / "candidate")
    try:
        replay = replay_backend.ReplayBackend(recordings, max_wait_s=0)
        demo.run_demo(agents.AgentRunner(replay), database, data_dir)
    finally:
        database.dispose()
    refuse = httpx2.MockTransport(demo._refuse)  # pyright: ignore[reportPrivateUsage]
    runner = agents.AgentRunner(replay_backend.ReplayBackend(recordings, max_wait_s=0))
    watch = Watch(http=httpx2.Client(transport=refuse), runner=runner, ms_client_id=None)
    app = create_app(data_dir, watch=watch, database_dir=tmp_path / "database",
                     backup_dir=tmp_path / "backups")  # fmt: skip

    with TestClient(app, base_url="http://127.0.0.1") as client:
        waiting = _drafted(client)["id"]
        assert _check(client, waiting) == 204
        with Session(app.state.engine) as session:
            application = session.get_one(Application, waiting)
            assert (application.state, application.fill_error) == ("answers_checked", None)
            assert application.fill_plan and application.filled_fields is None
        assert client.get(f"/demo/forms/{waiting}").status_code == 404
    assert not (data_dir / "applications" / str(waiting) / "filled.png").exists()
    assert isolated == []


def test_a_search_in_the_demo_goes_through_several_sites_and_reaches_no_network(
    monkeypatch: pytest.MonkeyPatch, isolated: list[object]
):
    monkeypatch.setattr(demo_fill, "SCAN_STEP_S", 0.05)

    def visit(client: TestClient) -> tuple[dict[str, Any], set[str], dict[str, Any]]:
        before = client.get("/api/scan").json()
        assert client.post("/api/scan").status_code == 202
        seen: set[str] = set()
        while (status := client.get("/api/scan").json())["running"]:
            seen.update(status["services_used"])
        return before, seen, status

    before, seen, after = _run_demo(monkeypatch, visit)
    sites = {name for name in before["last_24h"] if name.startswith("alert_")}
    assert len(sites) >= 3  # the offers came from several sites
    assert sites <= seen and "triage" in seen
    assert after["last_scan"]["finished_at"] and after["last_scan"]["errors"] == []
    assert after["last_scan"]["new_offers"] == 0
    assert isolated == []
