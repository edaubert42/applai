"""One job, one application (#1456): an application whose form is already another application's is
dropped by applAI as its duplicate as soon as the form's URL is known, before any agent or fill.
The real app on a real database; the network and the models are mocked."""

from pathlib import Path
from typing import Any
from urllib.parse import quote

import pytest
from chrome_reading import CV, EXTENSION, NAME, Chrome, chrome_app, form_read, get_application
from code_filling import FORM as FIELDS
from code_filling import (
    NO_FORM,
    NOON,
    PAGE,
    TAB,
    agent_names,
    overlapping_calls,
    post_form,
    state_moves,
)
from code_filling import engine as engine  # fixture
from copilot_tab_asks import accept_offer, post_tab
from fake_notion import NOTION_YAML, TOKEN, FakeNotion
from fake_notion import notion as notion  # fixture
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.models import Application, Label, Offer

SITE = "https://careers.northwind.example"
JOB = f"{SITE}/offres/data-engineer-4512"  # the offer's page on the company's site, its form
LINKEDIN = "https://www.linkedin.com/jobs/view/4012345678/"
BOARD = "https://jobs.example.org/offres/northwind-42"
DROP = ("created", "dropped", "form_capture")


def _client(tmp_path: Path, backend: Chrome | None = None, **pages: str) -> TestClient:
    app = chrome_app(tmp_path, backend or Chrome(), clock=lambda: NOON, pages=pages)
    return TestClient(app, base_url="http://127.0.0.1")


def _known(
    engine: Engine,
    state: str = "sent",
    url: str = JOB,
    title: str = "Data engineer",
    company: str = "Northwind",
    location: str | None = None,
    **values: Any,
) -> int:
    """An application applAI already has, of the company's own offer."""
    named = {"title": title, "company": company, "location": location}
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=url, state="accepted", **named)
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, **values)
        session.add(application)
        session.flush()
        return application.id


def _give_page(client: TestClient, aid: int, form: str) -> int:
    """The extension's fetch of the LinkedIn offer's page, whose « Postuler » leads to form."""
    link = f"https://www.linkedin.com/safety/go/?url={quote(form, safe='')}"
    body = {"html": f'<a href="{link}">Postuler</a>'}
    path = f"/api/browser/apply-links/{aid}"
    return client.post(path, json=body, headers=EXTENSION).status_code


def _states(engine: Engine, *ids: int) -> list[str]:
    return [get_application(engine, aid).state for aid in ids]


def _row(client: TestClient, aid: int) -> dict[str, Any]:
    board = client.get("/api/applications").json()
    return next(row for rows in board.values() for row in rows if row["id"] == aid)


def _rescue(client: TestClient, aid: int) -> Any:
    return client.post(f"/api/applications/{aid}/rescue")


def _drop(client: TestClient, aid: int) -> None:
    dropped = client.post(f"/api/applications/{aid}/drop", json={"reasons": ["salary"]})
    assert dropped.status_code == 204


@pytest.mark.parametrize("decision", ["interested", "fast_apply"])
@pytest.mark.parametrize(
    "values",
    [
        {"state": "sent"},
        {"state": "refused"},
        {"state": "drafted"},
        {"state": "created"},
        {"state": "created", "by_hand_at": NOON},
    ],
)
def test_a_linkedin_offer_whose_form_is_another_application_s_offer_is_dropped_before_any_agent(
    tmp_path: Path, engine: Engine, values: dict[str, Any], decision: str
):
    kept, backend = _known(engine, **values), Chrome(form_read(NAME, CV))
    before = get_application(engine, kept)

    with _client(tmp_path, backend) as client:
        aid = accept_offer(client, engine, decision, url=LINKEDIN)
        assert _give_page(client, aid, f"{JOB}?src=LinkedIn") == 204
        row = _row(client, aid)
        asked = client.get("/api/browser/code-fills", headers=EXTENSION).json()
        tab = post_tab(client, aid).status_code

    named = {"id": kept, "title": "Data engineer", "company": "Northwind"}
    assert (row["state"], row["reasons"], row["duplicate_of"]) == ("dropped", ["duplicate"], named)
    assert state_moves(engine, aid)[-1] == DROP
    assert (asked, tab, agent_names(backend)) == ([], 409, [])  # no tab, no reader, no Drafting
    after = get_application(engine, kept)
    assert (after.state, after.updated_at) == (before.state, before.updated_at)
    with Session(engine) as session:  # applAI's drop, not a decision of the candidate's
        assert {label.level for label in session.scalars(select(Label))} == {"offer"}


def test_an_application_dropped_does_not_count_and_the_new_one_is_read(
    tmp_path: Path, engine: Engine
):
    dropped, backend = _known(engine, "dropped"), Chrome(form_read(NAME, CV))

    with _client(tmp_path, backend) as client:
        aid = accept_offer(client, engine, "fast_apply", url=LINKEDIN)
        assert _give_page(client, aid, JOB) == 204

    assert (_states(engine, dropped), agent_names(backend)[0]) == (["dropped"], "form_reader")
    assert get_application(engine, aid).read_in_chrome_at is not None


@pytest.mark.parametrize("source", ["find_form", "search", "paste", "capture", "agent", "step"])
def test_the_check_runs_wherever_the_form_s_url_comes_from(
    tmp_path: Path, engine: Engine, source: str
):
    on_ats = "https://jobs.lever.co/northwind/7c1e-data-engineer"  # its « Postuler » is a step
    job = f"{on_ats}/apply-4512" if source == "step" else JOB
    kept, backend = _known(engine, url=job), Chrome(form_read(NAME, CV))
    offer = f"{SITE}/annonces/7731" if source == "find_form" else BOARD
    pages = {offer: f'<a href="{JOB}">Postuler</a>'} if source in ("find_form", "search") else {}
    answers = list[str]()

    with _client(tmp_path, backend, **pages) as client:
        if source in ("capture", "agent", "step"):  # in the candidate's tab, on copilot
            url = on_ats if source == "step" else JOB.replace("/offres/", "/annonces/")
            body = {
                "url": url,
                "html": PAGE.replace("Data", "Lead data"),
                "tab_id": TAB,
                "language": "fr",
                "photo": "auto",
                "code_fill": True,
            }
            started = client.post("/api/browser/copilot", json=body, headers=EXTENSION)
            aid = started.json()["application_id"]
            fields = FIELDS if source == "capture" else NO_FORM
            if source == "step":
                followed = post_form(client, aid, NO_FORM, url=url, apply_href=job).json()
                assert (followed["answer"], followed["url"]) == ("follow", job)
            answers = [post_form(client, aid, fields, url=job).json()["answer"]]
        else:
            aid = accept_offer(client, engine, "fast_apply", url=offer)
        if source == "search":  # no Google Jobs page: the offer's page gives the form
            path = f"/api/browser/apply-links/{aid}/failure"
            assert client.post(path, json={}, headers=EXTENSION).status_code == 204
        if source == "paste":
            path = f"/api/applications/{aid}/form-url"
            assert client.put(path, json={"url": JOB}).status_code == 200
        row = _row(client, aid)

    assert (row["state"], row["duplicate_of"]["id"], row["form_url"]) == ("dropped", kept, job)
    assert answers in ([], ["done"])  # nothing to fill, nothing to follow
    assert "form_reader" not in agent_names(backend) and "drafting" not in agent_names(backend)
    assert get_application(engine, aid).form_fields is None


LEVER = "https://jobs.lever.co/northwind/7c1e0a52-4b1d-4c55-9d3f-2f6a1b0c9e8d"
WORKDAY = "https://northwind.wd3.myworkdayjobs.com/fr-FR/Careers/job/Lyon/Data_R-0042"


@pytest.mark.parametrize(
    ("known", "form", "same"),
    [
        (JOB, f"{JOB}/?utm_source=x&idOrigine=2741&trk=a&gh_src=b&lever-source=c&source=d", True),
        (JOB.replace("https", "http"), JOB, True),
        (f"{SITE}/apply?job=1&src=A", f"{SITE}/apply?src=B&job=1", True),
        (f"{SITE}/apply?job=1&src=A", f"{SITE}/apply?job=2&src=A", False),
        (f"{SITE}/apply?ref=FR-20417", f"{SITE}/apply?ref=FR-20417&src=A", True),
        (f"{SITE}/jobs/data-engineer-f-h/apply", f"{SITE}/jobs/data-engineer-f-h/apply", True),
        (LEVER, f"{LEVER}/apply?source=LinkedIn", True),  # an ATS's offer and its form
        (WORKDAY, f"{WORKDAY}/apply", True),
        (JOB, f"{JOB}/apply", False),  # another path, another host
        (JOB, JOB.replace("careers.", "jobs."), False),
        (f"{JOB}#/job/12", f"{JOB}#/job/13", False),
        # A page shared by several jobs names none: nothing is dropped.
        (f"{SITE}/apply", f"{SITE}/apply?src=LinkedIn", False),
        (f"{SITE}/apply?ref=linkedin", f"{SITE}/apply?ref=linkedin", False),
        (f"{SITE}/apply?ref=linkedin-2026", f"{SITE}/apply?ref=linkedin-2026", False),
        (f"{SITE}/apply?id=northwind", f"{SITE}/apply?id=northwind", False),
        (f"{SITE}/apply?job=stage", f"{SITE}/apply?job=stage", False),
        (f"{SITE}/apply?job=stage-6-mois", f"{SITE}/apply?job=stage-6-mois", False),
        (f"{SITE}/apply?job=2026", f"{SITE}/apply?job=2026", False),
        (f"{SITE}/apply?job=data-engineer", f"{SITE}/apply?job=data-engineer", True),
        (f"{SITE}/2026/12/step-2/apply", f"{SITE}/2026/12/step-2/apply", False),
        (f"{SITE}/northwind/apply", f"{SITE}/northwind/apply", False),
        (f"{SITE}/entreprise/4512/apply", f"{SITE}/entreprise/4512/apply", False),
        (f"{SITE}/stage-data/apply", f"{SITE}/stage-data/apply", False),
        (f"{SITE}/ml-scientist/apply", f"{SITE}/ml-scientist/apply", False),  # of one offer's title
    ],
)
def test_one_form_is_one_page_that_names_a_job_whatever_site_the_visitor_comes_from(
    tmp_path: Path, engine: Engine, known: str, form: str, same: bool
):
    title = "Stage ML scientist" if "scientist" in form else "Stage data engineer (F/H)"
    kept = _known(engine, title=title, url=BOARD, form_url=known)

    with _client(tmp_path) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        assert _give_page(client, aid, form) == 204

    assert _states(engine, kept, aid) == ["sent", "dropped" if same else "created"]


@pytest.mark.parametrize(
    ("number", "same"),
    [("360", False), ("1789", False), ("69", False), ("24", False), ("365", False), ("36", True)],
)
def test_a_number_of_the_company_the_place_or_the_title_names_no_job(
    tmp_path: Path, engine: Engine, number: str, same: bool
):
    form, title = f"{SITE}/apply?id={number}", "Data engineer 24 h, Vision 365"
    company, place = "Northwind 360 (groupe 1789)", "Lyon (69)"
    kept = _known(engine, url=BOARD, title=title, company=company, location=place, form_url=form)

    with _client(tmp_path) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        assert _give_page(client, aid, form) == 204

    assert _states(engine, kept, aid) == ["sent", "dropped" if same else "created"]


def test_two_jobs_with_one_company_and_title_are_two_applications(tmp_path: Path, engine: Engine):
    kept = _known(engine)

    with _client(tmp_path) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        assert _give_page(client, aid, JOB.replace("4512", "4513")) == 204

    assert _states(engine, kept, aid) == ["sent", "created"]


def test_the_offer_s_own_page_that_is_a_sent_application_s_form_is_the_same_job(
    tmp_path: Path, engine: Engine
):
    kept = _known(engine, url=LINKEDIN, form_url=f"{JOB}?src=LinkedIn")

    with _client(tmp_path, None, **{JOB: f'<a href="{LEVER}">Postuler</a>'}) as client:
        aid = accept_offer(client, engine, url=JOB)  # its own link leads one step further

    assert _states(engine, kept, aid) == ["sent", "dropped"]


@pytest.mark.parametrize("nth", [2, 3])  # each reads its application before the other commits
@pytest.mark.parametrize("pasted", [False, True])
def test_of_two_offers_of_one_form_learnt_at_once_one_goes_on(
    tmp_path: Path, engine: Engine, pasted: bool, nth: int
):
    with _client(tmp_path) as client:
        first = accept_offer(client, engine, url=LINKEDIN)
        second = accept_offer(client, engine, url=LINKEDIN.replace("5678", "5679"))
        path = f"/api/applications/{second}/form-url"
        paste = lambda: client.put(path, json={"url": JOB}).status_code  # noqa: E731
        fetch = lambda: _give_page(client, second, JOB)  # noqa: E731
        both = overlapping_calls(
            client, paste if pasted else fetch, lambda: _give_page(client, first, JOB), nth=nth
        )
        dropped = _row(client, second)

    assert both == [200 if pasted else 204, 204]
    assert _states(engine, first, second) == ["created", "dropped"]  # never both nor none
    assert dropped["duplicate_of"]["id"] == first
    assert get_application(engine, first).form_url == JOB


@pytest.mark.parametrize(
    ("newer", "states"),
    [
        ({"state": "created"}, ["created", "dropped"]),
        ({"state": "created", "copilot_at": NOON}, ["dropped", "created"]),
        ({"state": "created", "by_hand_at": NOON}, ["dropped", "created"]),
        ({"state": "drafted"}, ["dropped", "drafted"]),
        ({"state": "sent"}, ["dropped", "sent"]),
    ],
)
def test_an_older_application_that_learns_its_form_last_gives_way_to_one_worked_on(
    tmp_path: Path, engine: Engine, newer: dict[str, Any], states: list[str]
):
    with _client(tmp_path) as client:
        older = accept_offer(client, engine, url=LINKEDIN)
        other = _known(engine, form_url=JOB, **newer)
        assert _give_page(client, older, JOB) == 204

    assert _states(engine, older, other) == states


def test_a_duplicate_is_rescued_only_once_the_kept_one_is_dropped_then_its_form_is_read(
    tmp_path: Path, engine: Engine
):
    kept, backend = _known(engine, "drafted"), Chrome(form_read(NAME, CV))

    with _client(tmp_path, backend) as client:
        aid = accept_offer(client, engine, "fast_apply", url=LINKEDIN)
        assert _give_page(client, aid, JOB) == 204
        refused = _rescue(client, aid)
        still = _row(client, aid)
        _drop(client, kept)
        rescued = _rescue(client, aid)
        back = _row(client, aid)
        reversed_ = _rescue(client, kept)  # any dropped one whose form a live one has

    named = {"application_id": kept, "title": "Data engineer", "company": "Northwind"}
    assert (refused.status_code, refused.json()["detail"]) == (
        409,
        {"duplicate": named | {"sent": False}},
    )
    assert (still["state"], still["duplicate_of"]["id"]) == ("dropped", kept)
    assert (rescued.status_code, back["state"], back["duplicate_of"], back["reasons"]) == (
        204,
        "drafted",
        None,
        [],
    )
    assert agent_names(backend)[0] == "form_reader"
    assert (reversed_.status_code, _states(engine, kept)) == (409, ["dropped"])


def test_a_tab_showing_another_form_than_the_one_stored_is_checked_too(
    tmp_path: Path, engine: Engine
):
    kept, backend = _known(engine), Chrome()

    with _client(tmp_path, backend) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        assert _give_page(client, aid, BOARD) == 204
        assert post_tab(client, aid).status_code == 202
        answer = post_form(client, aid, url=JOB).json()["answer"]  # the site redirected there
        row = _row(client, aid)

    assert (answer, row["duplicate_of"]["id"], row["form_url"]) == ("done", kept, JOB)
    assert (agent_names(backend), get_application(engine, aid).form_fields) == ([], None)


@pytest.mark.parametrize("fields", [FIELDS, NO_FORM])
def test_the_application_kept_stores_the_form_so_the_older_one_stays_dropped(
    tmp_path: Path, engine: Engine, fields: Any
):
    older = _known(engine, "created", url=BOARD, form_url=JOB)

    with _client(tmp_path) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        path = f"/api/browser/apply-links/{aid}"  # no link: the tab opened on it shows the form
        client.post(path, json={"html": ""}, headers=EXTENSION)
        assert post_tab(client, aid).status_code == 202
        post_form(client, aid, fields, url=JOB)
        rescued = _rescue(client, older)

    assert rescued.status_code == 409
    assert rescued.json()["detail"]["duplicate"]["application_id"] == aid
    assert get_application(engine, aid).form_url == JOB


@pytest.mark.parametrize("copilot", [False, True])
def test_a_rescued_duplicate_that_asked_for_a_tab_is_listed_again(
    tmp_path: Path, engine: Engine, copilot: bool
):
    kept = _known(engine, "drafted")

    with _client(tmp_path) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        if copilot:  # its page had no link: the tab opened on it shows the form
            path = f"/api/browser/apply-links/{aid}"
            client.post(path, json={"html": ""}, headers=EXTENSION)
            assert post_tab(client, aid).status_code == 202
            assert post_form(client, aid, url=JOB).json()["answer"] == "done"
        else:
            assert _give_page(client, aid, JOB) == 204
        _drop(client, kept)
        assert _rescue(client, aid).status_code == 204
        asked = client.get("/api/browser/code-fills", headers=EXTENSION).json()

    assert asked == [{"application_id": aid, "url": JOB, "front": False, "tab_id": None}]


def test_two_overlapping_rescues_of_one_form_bring_back_one_application(
    tmp_path: Path, engine: Engine
):
    kept = _known(engine, "drafted")

    with _client(tmp_path) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        assert _give_page(client, aid, JOB) == 204
        _drop(client, kept)
        both = overlapping_calls(
            client, lambda: _rescue(client, kept), lambda: _rescue(client, aid)
        )

    assert sorted(answer.status_code for answer in both) == [204, 409]
    assert _states(engine, kept, aid).count("dropped") == 1


def test_a_duplicate_already_there_stays_and_leaves_one_notion_row_for_the_job(
    tmp_path: Path, engine: Engine, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch
):
    (tmp_path / "notion.yaml").write_text(NOTION_YAML)
    monkeypatch.setenv("APPLAI_NOTION_TOKEN", TOKEN)
    monkeypatch.setattr("applai.notion.client.NOTION_API", notion.url)
    notion.rows = []
    kept = _known(engine, "drafted", form_url=JOB)
    there = _known(engine, "drafted", url=BOARD, form_url=JOB)  # before applAI checked forms

    with _client(tmp_path) as client:
        aid = accept_offer(client, engine, url=LINKEDIN)
        assert _give_page(client, aid, JOB) == 204
        assert client.post(f"/api/applications/{kept}/sent-outside").status_code == 204

    assert _states(engine, kept, there, aid) == ["sent", "drafted", "dropped"]
    written = [body for path, _, body in notion.requests if path == "/v1/pages"]
    assert [body["properties"]["Lien"] for body in written] == [{"url": JOB}]


def test_an_archived_application_is_still_the_one_its_form_duplicates(
    tmp_path: Path, engine: Engine
):
    kept = _known(engine)

    with _client(tmp_path, Chrome(form_read(NAME, CV))) as client:
        archive = client.post(f"/api/applications/{kept}/archive", json={"reasons": []})
        assert archive.status_code == 204
        aid = accept_offer(client, engine, "interested", url=LINKEDIN)
        assert _give_page(client, aid, f"{JOB}?src=LinkedIn") == 204
        row = _row(client, aid)

    assert (row["state"], row["reasons"], row["duplicate_of"]["id"]) == (
        "dropped",
        ["duplicate"],
        kept,
    )
