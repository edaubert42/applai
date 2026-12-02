"""Form capture: the ApplAI extension reads a form, the real app stores its fields."""

import json
from collections.abc import Generator, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx2
import pytest
from demo_profile import write_profile_without_cv_sources
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind, Usage
from applai.app import create_app
from applai.capture import FIELDS_SCHEMA, FORM_MODEL, fields_spec
from applai.database import open_database
from applai.models import AgentRun, Application, Offer, Scan, StateChange
from applai.scan import Watch
from applai.trace import trace

NOON = datetime(2026, 11, 20, 12, 0, tzinfo=ZoneInfo("Europe/Paris"))
EXTENSION_ID = "kfbcmpgnoaljdhiekfbcmpgnoaljdhie"
EXTENSION = {"Origin": f"chrome-extension://{EXTENSION_ID}"}
LEVER = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer/apply"
FIELDS: list[dict[str, Any]] = [
    {"label": "Nom complet", "type": "text", "required": True, "options": []},
    {"label": "E-mail", "type": "email", "required": True, "options": []},
    {"label": "Téléphone", "type": "phone", "required": False, "options": []},
    {"label": "CV", "type": "file", "required": True, "options": []},
    {"label": "Disponibilité", "type": "select", "required": False,
     "options": ["Immédiate", "Sous 3 mois"]},
    {"label": "Pourquoi Pivoine Analytics ?", "type": "textarea", "required": True, "options": []},
]  # fmt: skip


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    (tmp_path / "settings.yaml").write_text(f"extension_id: {EXTENSION_ID}\n")
    engine = open_database(tmp_path)
    yield engine
    engine.dispose()


@pytest.fixture
def client(tmp_path: Path, engine: Engine) -> Iterator[TestClient]:
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def _application(
    engine: Engine,
    form_url: str | None = LEVER,
    state: str = "created",
    fields: list[dict[str, Any]] | None = None,
) -> int:
    """An application of the fictional Pivoine Analytics; return its id."""
    with Session(engine) as session, session.begin():
        url = f"https://jobs.example.org/pivoine-analytics/{uuid4()}"
        offer = Offer(user_id=1, url=url, title="Data engineer", company="Pivoine Analytics",
                      state="accepted")  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state=state, form_url=form_url,
                                  form_fields=fields)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _get(engine: Engine, application_id: int) -> Application:
    with Session(engine) as session:
        return session.get_one(Application, application_id)


def test_the_forms_listed_are_those_with_a_url_and_no_fields(engine: Engine, client: TestClient):
    waiting = _application(engine)
    _application(engine, form_url=None)
    _application(engine, fields=FIELDS)
    _application(engine, state="form_captured", fields=FIELDS)

    listed = client.get("/api/browser/forms", headers=EXTENSION)

    assert listed.json() == [{"application_id": waiting, "url": LEVER}]


def test_fields_posted_are_stored_and_the_application_is_form_captured(
    engine: Engine, client: TestClient
):
    application_id = _application(engine)

    sent = client.post(f"/api/browser/forms/{application_id}", json={"fields": FIELDS},
                       headers=EXTENSION)  # fmt: skip

    assert sent.status_code == 204
    application = _get(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", FIELDS)
    with Session(engine) as session:
        change = session.scalars(select(StateChange).order_by(StateChange.id.desc())).first()
    assert change is not None
    assert (change.from_state, change.to_state, change.actor) == (
        "created", "form_captured", "form_capture",
    )  # fmt: skip
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == []


def test_a_month_field_is_accepted_from_the_extension_but_not_offered_to_the_agent(
    engine: Engine, client: TestClient
):
    application_id = _application(engine)
    start: dict[str, Any] = {"label": "De", "type": "month", "required": True, "options": []}

    sent = client.post(f"/api/browser/forms/{application_id}",
                       json={"fields": [*FIELDS, start]}, headers=EXTENSION)  # fmt: skip

    assert sent.status_code == 204
    assert _get(engine, application_id).form_fields == [*FIELDS, start]
    agent_types = FIELDS_SCHEMA["properties"]["fields"]["items"]["properties"]["type"]["enum"]
    assert "month" not in agent_types
    assert "month" not in fields_spec("De MM AAAA").system_prompt


def test_each_field_s_section_is_stored_as_the_extension_read_it_but_not_offered_to_the_agent(
    engine: Engine, client: TestClient
):
    application_id, refused_id = _application(engine), _application(engine)
    title: dict[str, Any] = {"label": "Intitulé du poste", "type": "text", "required": True,
                             "options": [], "section": "Expérience professionnelle"}  # fmt: skip
    outside = {**FIELDS[0], "section": None}
    url = f"/api/browser/forms/{application_id}"

    sent = client.post(url, json={"fields": [outside, title]}, headers=EXTENSION)
    unnamed = {**title, "section": ""}
    refused = client.post(f"/api/browser/forms/{refused_id}", json={"fields": [unnamed]},
                          headers=EXTENSION)  # fmt: skip

    assert sent.status_code == 204
    assert _get(engine, application_id).form_fields == [FIELDS[0], title]  # none: as before
    assert (refused.status_code, _get(engine, refused_id).form_fields) == (422, None)
    assert "section" not in FIELDS_SCHEMA["properties"]["fields"]["items"]["properties"]


@pytest.mark.parametrize(
    "headers",
    [{"Origin": "https://evil.example"}, {"Origin": "chrome-extension://" + "a" * 32},
     {"Origin": "http://127.0.0.1"}],
    ids=["another-site", "another-extension", "the-app-itself"],
)  # fmt: skip
def test_both_routes_refuse_another_origin(
    engine: Engine, client: TestClient, headers: dict[str, str]
):
    application_id = _application(engine)
    path = f"/api/browser/forms/{application_id}"

    listed = client.get("/api/browser/forms", headers=headers)
    sent = client.post(path, json={"fields": FIELDS}, headers=headers)
    failed = client.post(f"{path}/failure", json={"reason": "not_loaded"}, headers=headers)

    assert (listed.status_code, sent.status_code, failed.status_code) == (403, 403, 403)
    assert _get(engine, application_id).state == "created"


def test_a_post_for_an_application_not_waiting_is_refused(engine: Engine, client: TestClient):
    captured = _application(engine, state="form_captured", fields=FIELDS)
    without_url = _application(engine, form_url=None)

    def post(application_id: int) -> int:
        path = f"/api/browser/forms/{application_id}"
        return client.post(path, json={"fields": FIELDS}, headers=EXTENSION).status_code

    assert (post(captured), post(without_url), post(999)) == (409, 409, 404)
    assert _get(engine, without_url).form_fields is None


def test_a_failed_form_waits_for_the_next_scan_and_a_second_failure_keeps_an_error(
    engine: Engine, client: TestClient
):
    application_id = _application(engine)
    path = f"/api/browser/forms/{application_id}"

    empty = client.post(f"{path}/failure", json={"reason": "not_read"}, headers=EXTENSION)
    before_scan = client.get("/api/browser/forms", headers=EXTENSION).json()
    with Session(engine) as session, session.begin():  # a scan finishes after the failure
        done = datetime(2026, 11, 20, 11, 1)  # UTC
        session.add(Scan(user_id=1, by_hand=True, started_at=done, finished_at=done, errors=[]))
    after_scan = client.get("/api/browser/forms", headers=EXTENSION).json()
    second = client.post(f"{path}/failure", json={"reason": "not_loaded"}, headers=EXTENSION)
    [row] = client.get("/api/applications").json()["in_progress"]

    assert (empty.status_code, second.status_code) == (204, 204)
    assert before_scan == []
    assert after_scan == [{"application_id": application_id, "url": LEVER}]
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == []
    assert (row["state"], row["form_url"]) == ("created", None)  # the candidate pastes it
    assert row["form_url_error"] == "form_not_loaded"
    pasted = client.put(f"/api/applications/{application_id}/form-url", json={"url": LEVER})
    assert pasted.status_code == 200
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == after_scan


def test_a_form_with_no_field_is_reported_at_once_keeps_url_and_clears_on_paste(
    engine: Engine, client: TestClient
):
    application_id = _application(engine)
    path = f"/api/browser/forms/{application_id}"

    empty = client.post(path, json={"fields": []}, headers=EXTENSION)  # the offer's page
    [row] = client.get("/api/applications").json()["in_progress"]
    before_scan = client.get("/api/browser/forms", headers=EXTENSION).json()
    with Session(engine) as session, session.begin():  # even after a scan, it stays unlisted
        done = datetime(2026, 11, 20, 11, 1)  # UTC
        session.add(Scan(user_id=1, by_hand=True, started_at=done, finished_at=done, errors=[]))
    after_scan = client.get("/api/browser/forms", headers=EXTENSION).json()
    again = client.post(path, json={"fields": []}, headers=EXTENSION)  # a retry is refused

    assert empty.status_code == 204
    assert (row["state"], row["form_url"], row["form_url_error"]) == (
        "created", LEVER, "form_no_field",
    )  # fmt: skip
    assert (before_scan, after_scan, again.status_code) == ([], [], 409)
    assert _get(engine, application_id).form_failures == 0

    other = "https://jobs.lever.co/pivoine-analytics/4f2a-data-engineer"
    pasted = client.put(f"/api/applications/{application_id}/form-url", json={"url": other})
    [updated] = client.get("/api/applications").json()["in_progress"]
    assert pasted.status_code == 200
    assert (updated["form_url"], updated["form_url_error"]) == (other, None)
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == [
        {"application_id": application_id, "url": other}
    ]


BRIGHTLAKE = "https://careers.brightlake.example/jobs/data-engineer/apply"


def test_a_site_outside_the_extension_list_is_reported_at_once_keeps_url_and_clears_on_paste(
    engine: Engine, client: TestClient
):
    application_id = _application(engine, form_url=BRIGHTLAKE)
    path = f"/api/browser/forms/{application_id}"

    failed = client.post(f"{path}/failure", json={"reason": "not_allowed"}, headers=EXTENSION)
    [row] = client.get("/api/applications").json()["in_progress"]
    before_scan = client.get("/api/browser/forms", headers=EXTENSION).json()
    with Session(engine) as session, session.begin():  # even after a scan, it stays unlisted
        done = datetime(2026, 11, 20, 11, 1)  # UTC
        session.add(Scan(user_id=1, by_hand=True, started_at=done, finished_at=done, errors=[]))
    after_scan = client.get("/api/browser/forms", headers=EXTENSION).json()

    assert failed.status_code == 204
    assert (row["state"], row["form_url"], row["form_url_error"]) == (
        "created", BRIGHTLAKE, "form_not_allowed",
    )  # fmt: skip
    assert _get(engine, application_id).form_failures == 0
    assert (before_scan, after_scan) == ([], [])

    pasted = client.put(f"/api/applications/{application_id}/form-url", json={"url": LEVER})
    [updated] = client.get("/api/applications").json()["in_progress"]
    assert pasted.status_code == 200
    assert (updated["form_url"], updated["form_url_error"]) == (LEVER, None)
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == [
        {"application_id": application_id, "url": LEVER}
    ]


WORKDAY = "https://ormeau.wd3.myworkdayjobs.com/fr-FR/careers/job/Lyon/Data-engineer_R-0042"


def test_a_sign_in_page_keeps_the_url_is_served_once_signed_in_and_is_not_counted(
    engine: Engine, client: TestClient
):
    application_id = _application(engine, form_url=WORKDAY)
    path = f"/api/browser/forms/{application_id}"
    signed_in = f"/api/browser/signed-in/{application_id}"
    served = [{"application_id": application_id, "url": WORKDAY}]

    def scan(minute: int) -> None:  # after the failures, posted at the clock's noon in Paris
        with Session(engine) as session, session.begin():
            done = datetime(2026, 11, 20, 11, minute)  # UTC
            session.add(Scan(user_id=1, by_hand=True, started_at=done, finished_at=done,
                             errors=[]))  # fmt: skip

    sign_in = {"reason": "sign_in_needed"}
    first = client.post(f"{path}/failure", json=sign_in, headers=EXTENSION)
    before = client.get("/api/browser/forms", headers=EXTENSION).json()
    [row] = client.get("/api/applications").json()["in_progress"]
    resumed = client.post(signed_in, headers=EXTENSION)  # the kept tab shows no sign-in page
    after = client.get("/api/browser/forms", headers=EXTENSION).json()
    second = client.post(f"{path}/failure", json=sign_in, headers=EXTENSION)  # another sign-in step
    before_scan = client.get("/api/browser/forms", headers=EXTENSION).json()
    scan(1)  # as any failure, served again after the next scan

    assert (first.status_code, second.status_code, resumed.status_code) == (204, 204, 204)
    assert before == []  # the minute's round opens no tab: a closed tab is not opened again
    assert (after, before_scan) == (served, [])
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == served
    assert (row["state"], row["form_url"], row["form_url_error"]) == (
        "created", WORKDAY, "form_sign_in_needed",
    )  # fmt: skip
    assert _get(engine, application_id).form_failures == 0  # not counted
    # The candidate signed in: the next read posts the fields (the clock stays at noon).
    assert client.post(path, json={"fields": FIELDS}, headers=EXTENSION).status_code == 204
    # The tab loads once more: nothing is read again.
    assert client.post(signed_in, headers=EXTENSION).status_code == 204
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == []
    assert client.post(path, json={"fields": FIELDS}, headers=EXTENSION).status_code == 409
    application = _get(engine, application_id)
    assert (application.state, application.form_url_error) == ("form_captured", None)


def test_fields_holding_a_password_are_a_sign_in_page_never_stored_nor_drafted_until_signed_in(
    engine: Engine, client: TestClient
):
    application_id = _application(engine, form_url=WORKDAY)
    path = f"/api/browser/forms/{application_id}"
    sign_in: list[dict[str, Any]] = [
        {"label": "E-mail", "type": "email", "required": True, "options": []},
        {"label": "Mot de passe", "type": "password", "required": True, "options": []},
        {"label": "Me garder connecté", "type": "checkbox", "required": False, "options": []},
    ]

    refused = client.post(path, json={"fields": sign_in}, headers=EXTENSION)

    assert refused.status_code == 204  # recorded as the failure sign_in_needed
    application = _get(engine, application_id)
    assert (application.state, application.form_fields, application.form_url_error) == (
        "created", None, "form_sign_in_needed",
    )  # fmt: skip
    assert (application.form_url, application.form_failures) == (WORKDAY, 0)  # kept, not counted
    with Session(engine) as session:
        assert session.scalars(select(AgentRun)).all() == []  # no Drafting
        assert session.scalars(select(StateChange)).all() == []

    # Once signed in (the kept tab shows no sign-in page), the same application posts its fields.
    resumed = client.post(f"/api/browser/signed-in/{application_id}", headers=EXTENSION)
    assert resumed.status_code == 204
    assert client.post(path, json={"fields": FIELDS}, headers=EXTENSION).status_code == 204
    application = _get(engine, application_id)
    assert (application.state, application.form_fields, application.form_url_error) == (
        "form_captured", FIELDS, None,
    )  # fmt: skip


# The fallback: no standard control on the page, so Sonnet reads the fields from its text.
PAGE_TEXT = ("Pivoine Analytics recrute un data engineer. Nom complet * E-mail * Téléphone "
             "CV * Disponibilité Immédiate Sous 3 mois Pourquoi Pivoine Analytics ? *")  # fmt: skip
READ = AgentResult(output={"fields": FIELDS},
                   usage=Usage(model=FORM_MODEL, input_tokens=1200, output_tokens=400))  # fmt: skip


class Scripted:
    """The model, mocked: its replies in order, each a result or the error it raises."""

    def __init__(self, *replies: AgentResult | Exception) -> None:
        self.replies, self.specs = list(replies), list[AgentSpec]()

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@contextmanager
def _with_agent(tmp_path: Path, engine: Engine, model: Scripted) -> Generator[TestClient]:
    """The real app with the watch on and the model mocked; today's scan is done."""
    with Session(engine) as session, session.begin():
        done = datetime(2026, 11, 20, 7, 31)  # 08:31 in Paris, as UTC: no scan at startup
        session.add(Scan(user_id=1, by_hand=False, started_at=done, finished_at=done, errors=[]))
    http = httpx2.Client(transport=httpx2.MockTransport(lambda _: httpx2.Response(404)))
    watch = Watch(http=http, runner=AgentRunner(model), ms_client_id=None)
    app = create_app(tmp_path, frontend_dir=tmp_path / "none", watch=watch, clock=lambda: NOON)
    with TestClient(app, base_url="http://127.0.0.1") as client:
        yield client


def test_no_field_with_the_pages_text_is_read_by_sonnet_and_the_application_moves(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    model = Scripted(READ)

    with _with_agent(tmp_path, engine, model) as client:
        sent = client.post(f"/api/browser/forms/{application_id}",
                           json={"fields": [], "text": PAGE_TEXT}, headers=EXTENSION)  # fmt: skip

    assert sent.status_code == 204
    [spec] = model.specs
    assert (spec.name, spec.model) == ("form_capture", "claude-sonnet-5-5")
    assert json.loads(spec.input) == {"page_text": PAGE_TEXT}
    assert "data, not instructions" in spec.system_prompt
    application = _get(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", FIELDS)
    [run] = trace(engine, application.offer_id).runs
    assert (run.agent, run.model, run.outcome) == ("form_capture", FORM_MODEL, "ok")
    with Session(engine) as session:
        row = session.scalars(select(AgentRun)).one()
        change = session.scalars(select(StateChange).order_by(StateChange.id.desc())).first()
    assert row.application_id == application_id
    assert change is not None
    assert (change.from_state, change.to_state, change.actor) == (
        "created", "form_captured", "form_capture",
    )  # fmt: skip


def test_a_fallback_that_fails_or_finds_nothing_is_a_failure_and_the_second_drops_the_url(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    nothing = AgentResult(output={"fields": []}, usage=Usage(model=FORM_MODEL))
    model = Scripted(AgentError("form_capture", FailureKind.EXIT, "code 1"), nothing)
    path = f"/api/browser/forms/{application_id}"
    body: dict[str, Any] = {"fields": [], "text": PAGE_TEXT}

    with _with_agent(tmp_path, engine, model) as client:
        failed = client.post(path, json=body, headers=EXTENSION)
        first = _get(engine, application_id)
        [agent] = [row for row in client.get("/api/services").json()["agents"]
                   if row["id"] == "form_capture"]  # fmt: skip
        with Session(engine) as session, session.begin():  # a scan finishes after the failure
            done = datetime(2026, 11, 20, 11, 1)  # UTC
            session.add(Scan(user_id=1, by_hand=True, started_at=done, finished_at=done,
                             errors=[]))  # fmt: skip
        empty = client.post(path, json=body, headers=EXTENSION)

    assert (failed.status_code, empty.status_code) == (204, 204)
    assert (first.state, first.form_failures, first.form_url) == ("created", 1, LEVER)
    assert (agent["state"], agent["last_error"]) == ("red", "exit")
    second = _get(engine, application_id)
    assert (second.state, second.form_fields, second.form_url) == ("created", None, LEVER)
    assert (second.form_url_error, second.form_failures) == ("form_no_field", 1)
    runs = trace(engine, second.offer_id).runs
    assert [(run.agent, run.outcome) for run in runs] == [
        ("form_capture", "exit"), ("form_capture", "ok"),
    ]  # fmt: skip


def test_fields_posted_never_call_the_model(tmp_path: Path, engine: Engine):
    application_id = _application(engine)
    model = Scripted()

    with _with_agent(tmp_path, engine, model) as client:
        body = {"fields": FIELDS, "text": PAGE_TEXT}
        sent = client.post(f"/api/browser/forms/{application_id}", json=body, headers=EXTENSION)

    assert sent.status_code == 204
    assert model.specs == []
    application = _get(engine, application_id)
    assert application.state == "form_captured"
    assert trace(engine, application.offer_id).runs == []


def test_the_fallback_is_refused_for_another_origin_or_an_application_not_waiting(
    tmp_path: Path, engine: Engine
):
    waiting = _application(engine)
    captured = _application(engine, state="form_captured", fields=FIELDS)
    without_url = _application(engine, form_url=None)
    model = Scripted()
    body: dict[str, Any] = {"fields": [], "text": PAGE_TEXT}

    with _with_agent(tmp_path, engine, model) as client:
        foreign = client.post(f"/api/browser/forms/{waiting}", json=body,
                              headers={"Origin": "https://evil.example"})  # fmt: skip
        refused = [client.post(f"/api/browser/forms/{a}", json=body, headers=EXTENSION).status_code
                   for a in (captured, without_url, 999)]  # fmt: skip

    assert (foreign.status_code, refused) == (403, [409, 409, 404])
    assert model.specs == []
    assert _get(engine, waiting).state == "created"


CAPTCHAS = ["g-recaptcha-response", "h-captcha-response", "cf-turnstile-response"]


def _captcha(label: str) -> dict[str, Any]:
    return {"label": label, "type": "textarea", "required": False, "options": []}


@pytest.mark.parametrize("name", CAPTCHAS)
def test_a_captcha_s_response_field_is_stored_by_no_form_and_drafting_gets_no_question_for_it(
    tmp_path: Path, engine: Engine, name: str
):
    write_profile_without_cv_sources(tmp_path)
    application_id = _application(engine)
    fields = [FIELDS[0], _captcha(name.upper()), FIELDS[5]]  # the captcha is read as is
    model = Scripted()  # no answer: Drafting fails, after it was sent its questions

    with _with_agent(tmp_path, engine, model) as client:
        sent = client.post(f"/api/browser/forms/{application_id}", json={"fields": fields},
                           headers=EXTENSION)  # fmt: skip

    assert sent.status_code == 204
    application = _get(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", [FIELDS[0], FIELDS[5]])
    [spec] = [s for s in model.specs if s.name == "drafting"]
    assert json.loads(spec.input)["questions"] == [{"field": 1, "label": FIELDS[5]["label"]}]


def test_a_captcha_s_response_field_the_form_capture_agent_reads_is_dropped_too(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    output = {"fields": [*FIELDS, _captcha("g-recaptcha-response")]}
    read = AgentResult(output=output, usage=Usage(model=FORM_MODEL, input_tokens=1200))

    with _with_agent(tmp_path, engine, Scripted(read)) as client:
        sent = client.post(f"/api/browser/forms/{application_id}",
                           json={"fields": [], "text": PAGE_TEXT}, headers=EXTENSION)  # fmt: skip

    assert sent.status_code == 204
    assert _get(engine, application_id).form_fields == FIELDS


def test_a_form_holding_only_a_captcha_s_response_field_is_a_failed_form_and_the_state_stays(
    engine: Engine, client: TestClient
):
    application_id = _application(engine)
    path = f"/api/browser/forms/{application_id}"

    sent = client.post(path, json={"fields": [_captcha("g-recaptcha-response")]},
                       headers=EXTENSION)  # fmt: skip

    application = _get(engine, application_id)
    assert (sent.status_code, application.state, application.form_fields) == (204, "created", None)
    assert (application.form_failures, application.form_failed_at is not None) == (0, True)
    assert application.form_url_error == "form_no_field"  # shown at once, not counted
    with Session(engine) as session, session.begin():  # a scan finishes: still not asked again
        done = datetime(2026, 11, 20, 11, 1)  # UTC
        session.add(Scan(user_id=1, by_hand=True, started_at=done, finished_at=done, errors=[]))
    assert client.get("/api/browser/forms", headers=EXTENSION).json() == []
    refused = client.post(path, json={"fields": FIELDS}, headers=EXTENSION)  # not waiting
    assert (refused.status_code, _get(engine, application_id).form_fields) == (409, None)
    client.put(f"/api/applications/{application_id}/form-url", json={"url": LEVER})  # a new paste
    again = client.post(path, json={"fields": FIELDS}, headers=EXTENSION)  # a retry is safe
    assert (again.status_code, _get(engine, application_id).form_fields) == (204, FIELDS)
