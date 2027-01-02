"""Review reads the base answers Drafting is given (#1322), the salary, address and disability
only when a filled field shows them: an address the form_filler typed from a base answer, or from
the street kept in Review, is not missing from the profile (#1132). In the real app, with a real
database; the review model is mocked."""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from fastapi.testclient import TestClient
from helpers import offline_client
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, AgentRunner, AgentSpec, FailureKind, Usage
from applai.app import create_app
from applai.form.review.agent import REVIEW_MODEL
from applai.models import AgentRun, Application, Offer, StreetAnswer
from applai.watch.scan import Watch

STREET, POSTAL, ELSEWHERE = "12 rue de l'Exemple", "69003", "5 avenue Inconnue"
# The base answers Review reads only when a field shows them.
WITHHELD = {
    "salary_expectation": "Autour de 55 k€",
    "street": STREET,
    "postal_code": POSTAL,
    "disability": "Aucun handicap à déclarer",
}
FIELDS: list[dict[str, Any]] = [
    {"label": "Nom complet", "type": "text", "required": True, "options": []},
    {"label": "Address Line 1", "type": "text", "required": True, "options": []},
    {"label": "Postal Code", "type": "text", "required": True, "options": []},
]
ABSENT = "Absent du profil."


class _Reviewer:
    """The review model as seen live: it flags each filled text whose words it finds nowhere in
    the profile it reads. Each failure is raised in turn first."""

    def __init__(self, *failures: Exception) -> None:
        self.failures, self.specs = list(failures), list[AgentSpec]()

    def run(self, spec: AgentSpec) -> AgentResult:
        self.specs.append(spec)
        if self.failures:
            raise self.failures.pop(0)
        sent = json.loads(spec.input)
        known = json.dumps(sent["profile"], ensure_ascii=False)
        absent = [
            f["label"]
            for f in sent["filled_fields"]
            if f["type"] == "text" and not all(word in known for word in f["value"].split())
        ]
        problems = [{"severity": "blocking", "field": label, "message": ABSENT} for label in absent]
        return AgentResult(output={"problems": problems}, usage=Usage(model=REVIEW_MODEL))


@pytest.fixture
def data_dir(candidate_dir: Path) -> Path:
    """The fictional candidate, whose identity has no address: their base answers hold it."""
    path = candidate_dir / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert "street" not in profile["identity"] and "postal_code" not in profile["identity"]
    profile["base_answers"] |= {name: {"fr": v, "en": v} for name, v in WITHHELD.items()}
    path.write_text(yaml.safe_dump(profile, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return candidate_dir


def _filled(engine: Engine, street: str, postal: str = POSTAL) -> int:
    """An application to the fictional Pivoine Analytics, its form filled with this address."""
    return _form(engine, FIELDS, ["Jeanne Dupont", street, postal])


def _form(engine: Engine, fields: list[dict[str, Any]], values: list[str]) -> int:
    filled = [{"field": i, "value": value} for i, value in enumerate(values)]
    url = f"https://jobs.example.org/pivoine/{uuid4()}"
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=1, url=url, title="Data engineer", company="Pivoine Analytics", state="accepted"
        )
        session.add(offer)
        session.flush()
        app = Application(
            user_id=1, offer_id=offer.id, state="filled", form_fields=fields, filled_fields=filled
        )
        session.add(app)
        session.flush()
        return app.id


def _kept_street(engine: Engine, value: str) -> None:
    """The street the candidate answered in Review (applai.form.street_answers)."""
    with Session(engine) as session, session.begin():
        session.add(StreetAnswer(user_id=1, value=value))


def _client(data_dir: Path, backend: _Reviewer) -> TestClient:
    watch = Watch(http=offline_client(), runner=AgentRunner(backend), ms_client_id=None)
    app = create_app(data_dir, frontend_dir=data_dir / "none", watch=watch)
    return TestClient(app, base_url="http://127.0.0.1")


def _reviewed(data_dir: Path, application_id: int, backend: _Reviewer) -> dict[str, Any]:
    """Review asked through the app (« Relancer la relecture »), then read as the page reads it."""
    with _client(data_dir, backend) as client:
        assert client.post(f"/api/applications/{application_id}/review").status_code == 202
        return client.get(f"/api/applications/{application_id}/review").json()


def _flagged(review: dict[str, Any]) -> list[str]:
    return [p["field"] for p in review["problems"]]


@pytest.mark.parametrize("from_review", [False, True])
def test_an_address_filled_from_a_base_answer_gets_no_problem(
    engine: Engine, data_dir: Path, from_review: bool
):
    street = "3 place du Test" if from_review else STREET
    if from_review:
        _kept_street(engine, street)
    application_id = _filled(engine, street)

    review = _reviewed(data_dir, application_id, _Reviewer())

    assert (review["state"], review["review_error"], _flagged(review)) == ("reviewed", None, [])


def test_a_street_in_no_identity_base_answer_or_street_answer_is_still_flagged(
    engine: Engine, data_dir: Path
):
    _kept_street(engine, "3 place du Test")
    application_id = _filled(engine, ELSEWHERE)

    review = _reviewed(data_dir, application_id, _Reviewer())

    assert _flagged(review) == ["Address Line 1"]
    assert review["problems"][0]["message"] == ABSENT


def test_the_payload_holds_the_base_answers_drafting_is_given_and_no_withheld_one(
    engine: Engine, data_dir: Path
):
    _kept_street(engine, "3 place du Test")  # the page holds another: not sent
    elsewhere, matched = _filled(engine, ELSEWHERE, ""), _filled(engine, "3 PLACE du test ", "")
    backend = _Reviewer()

    _reviewed(data_dir, elsewhere, backend)
    _reviewed(data_dir, matched, backend)

    first, second = (json.loads(spec.input)["profile"] for spec in backend.specs)
    assert set(first["base_answers"]) == {"pitch", "availability", "work_authorization"}
    assert first["base_answers"]["availability"]["fr"] == "Disponible sous un mois."
    assert set(first) == {"identity", "base_answers", "targets", "facts"}
    assert second == first | {"street_answer": "3 place du Test"}
    for spec in backend.specs:
        assert not [value for value in WITHHELD.values() if value in spec.input]


@pytest.mark.parametrize("name", WITHHELD)
def test_a_withheld_base_answer_is_sent_alone_when_a_filled_field_shows_it(
    engine: Engine, data_dir: Path, name: str
):
    application_id = _form(engine, FIELDS[:2], ["Jeanne Dupont", WITHHELD[name].upper()])
    backend = _Reviewer()

    _reviewed(data_dir, application_id, backend)

    sent = json.loads(backend.specs[0].input)["profile"]["base_answers"]
    assert set(WITHHELD) & set(sent) == {name}
    assert sent[name] == {"fr": WITHHELD[name], "en": WITHHELD[name]}


def test_the_prompt_rests_a_sentence_on_a_base_answer_and_still_flags_the_rest(
    engine: Engine, data_dir: Path
):
    backend = _Reviewer()
    _reviewed(data_dir, _filled(engine, STREET), backend)

    prompt = " ".join(backend.specs[0].system_prompt.split())
    assert "A sentence may rest on a base answer, as on a fact" in prompt
    blocking, warning = prompt.split("Also `blocking`:")[1].split("`warning` for")
    assert "a contradiction with the facts, base answers or checked answers" in blocking
    assert "claim about the candidate that neither a fact nor a base answer" in warning


def test_a_profile_with_no_base_answers_gives_review_none(engine: Engine, data_dir: Path):
    path = data_dir / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8")) | {"base_answers": {}}
    path.write_text(yaml.safe_dump(profile, allow_unicode=True), encoding="utf-8")
    backend = _Reviewer()

    _reviewed(data_dir, _filled(engine, STREET), backend)

    assert list(json.loads(backend.specs[0].input)["profile"]) == ["identity", "targets", "facts"]


def test_a_failed_review_is_recorded_keeps_the_state_and_a_retry_reviews_once(
    engine: Engine, data_dir: Path
):
    application_id = _filled(engine, STREET)
    backend = _Reviewer(AgentError("review", FailureKind.TIMEOUT))

    failed = _reviewed(data_dir, application_id, backend)
    retried = _reviewed(data_dir, application_id, backend)
    with _client(data_dir, backend) as client:
        again = client.post(f"/api/applications/{application_id}/review").status_code

    assert (failed["state"], failed["problems"]) == ("filled", None)
    assert failed["review_error"] and "timeout" in failed["review_error"]
    assert (retried["state"], retried["review_error"], _flagged(retried)) == ("reviewed", None, [])
    assert again == 409
    with Session(engine) as session:
        runs = session.query(AgentRun.outcome).filter_by(application_id=application_id).all()
    assert len(backend.specs) == len(runs) == 2
