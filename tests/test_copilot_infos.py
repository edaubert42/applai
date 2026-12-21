"""Copilot's infos: the profile's values the candidate may copy into a field code could not fill,
served for an application, read from the profile at each call (#1232). The fictional profile, a
real database and the real app.

Paths covered: the profile read afresh at each call (edited between two calls), a profile that does
not load. The route only reads: no state is entered, cleared or restarted."""

from pathlib import Path
from typing import Any

import pytest
from demo_cv import demo_cv_sources
from pivoine_filling import data_dir as data_dir  # fixture
from pivoine_filling import filling_client
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.models import Application, Offer

FRENCH = "Nous cherchons un data engineer pour construire des pipelines dans notre équipe."
ENGLISH = "We are looking for a data engineer to build the pipelines of our team and the data."


def _application(
    engine: Engine,
    *,
    language: str | None = None,
    salary: str | None = None,
    description: str = FRENCH,
    user_id: int = 1,
) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(
            user_id=user_id,
            url="https://jobs.example.org/pivoine/1",
            state="accepted",
            title="Data engineer",
            company="Pivoine Analytics",
            description=description,
            salary=salary,
        )
        session.add(offer)
        session.flush()
        application = Application(
            user_id=user_id, offer_id=offer.id, state="answers_checked", copilot_language=language
        )
        session.add(application)
        session.flush()
        return application.id


def _infos(data_dir: Path, application_id: int) -> Any:
    with filling_client(data_dir) as client:
        return client.get(f"/api/browser/copilot/{application_id}/infos")


def _rows(response: Any, group: str) -> dict[str, str]:
    assert response.status_code == 200, response.text
    return {row["key"]: row["value"] for row in response.json() if row["group"] == group}


def test_identity_holds_the_profiles_email_and_phone_and_no_row_for_a_key_it_does_not_set(
    engine: Engine, data_dir: Path
):
    response = _infos(data_dir, _application(engine))

    assert _rows(response, "identity") == {
        "first_name": "Jeanne",
        "last_name": "Dupont",
        "email": "jeanne.dupont@example.org",
        "phone": "+33 6 00 00 00 00",
        "city": "Lyon",
    }


def test_the_base_answers_come_in_the_copilot_language(engine: Engine, data_dir: Path):
    response = _infos(data_dir, _application(engine, language="en", description=FRENCH))

    answers = _rows(response, "base_answers")
    assert answers["availability"] == "Available within one month."
    assert set(answers) == {"pitch", "availability", "work_authorization"}


def test_the_base_answers_come_in_the_offers_language_without_a_copilot_one(
    engine: Engine, data_dir: Path
):
    response = _infos(data_dir, _application(engine, description=ENGLISH))

    assert _rows(response, "base_answers")["availability"] == "Available within one month."


def test_the_base_answers_come_in_the_chosen_language_whatever_the_cv_sources(
    engine: Engine, data_dir: Path
):
    demo_cv_sources(data_dir, "fr")

    response = _infos(data_dir, _application(engine, language="en"))

    assert _rows(response, "base_answers")["availability"] == "Available within one month."


@pytest.mark.parametrize(
    ("salary", "announced", "figure"),
    [
        ("40 000 - 50 000 €", None, "50000"),  # the minimum, 52000, is above the range: its top
        ("45 000 - 60 000 €", None, "52000"),  # inside: the profile's minimum
        (None, 55000, "55000"),  # no range: announced
        (None, None, None),
    ],
)
def test_the_salary_is_the_figure_codes_fill_enters_and_no_row_without_one(
    engine: Engine, data_dir: Path, salary: str | None, announced: int | None, figure: str | None
):
    if announced:
        profile = data_dir / "profile.yaml"
        profile.write_text(
            profile.read_text().replace(
                "    currency: EUR\n", f"    currency: EUR\n    announced: {announced}\n"
            )
        )

    rows = _rows(_infos(data_dir, _application(engine, salary=salary)), "application")

    assert rows.get("salary") == figure


def test_an_unknown_application_and_another_users_are_404(engine: Engine, data_dir: Path):
    foreign = _application(engine, user_id=2)

    assert _infos(data_dir, foreign + 100).status_code == 404
    assert _infos(data_dir, foreign).status_code == 404


def test_a_profile_that_does_not_load_is_a_500_quoting_no_value(engine: Engine, data_dir: Path):
    application_id = _application(engine)
    profile = data_dir / "profile.yaml"
    profile.write_text(profile.read_text().replace("jeanne.dupont@example.org", "x") + "typo: 1\n")

    response = _infos(data_dir, application_id)

    assert response.status_code == 500
    assert "Dupont" not in response.text and "typo: 1" not in response.text
