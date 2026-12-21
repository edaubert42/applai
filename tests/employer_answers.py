"""A form asking « Avez-vous déjà travaillé chez nous ? », filled and reviewed in the real app."""

from pathlib import Path
from typing import Any

import yaml
from chrome_filling import (
    FILLED,
    ask_for_fills,
    fill_client,
    filled_result,
    opens_its_tab,
    plan_fill,
)
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session
from test_form_reader import (  # type: ignore[import-not-found]
    CV,
    NAME,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentResult, Usage
from applai.models import Application, Offer

EMPLOYERS = ["Exemple Conseil", "Exemplé Banque SAS"]

FR = {"label": "Avez-vous déjà travaillé chez nous ?", "type": "radio", "required": True,
      "options": ["Oui", "Non"]}  # fmt: skip
REVIEWED = AgentResult(output={"problems": []},
                       usage=Usage(model="claude-sonnet-5-5", duration_ms=1))  # fmt: skip


def write_employers(data_dir: Path, employers: list[str]) -> None:
    """The candidate lists their past employers in the profile."""
    path = data_dir / "profile.yaml"
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    written["employers"] = employers
    path.write_text(yaml.safe_dump(written, allow_unicode=True, sort_keys=False), encoding="utf-8")


def asking_application(engine: Engine, company: str, field: dict[str, Any]) -> int:
    """A planned application of company's offer whose form asks field, choice field 2."""
    application_id = _application(engine, state="answers_checked", form_fields=[NAME, CV, field],
                                  read_in_chrome_at=None)  # fmt: skip
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.execute(update(Offer).where(Offer.id == offer_id).values(company=company))
    return application_id


def filled_page(shown: str | None, pick: dict[str, Any]) -> AgentResult:
    """The form_filler's run: the page shows shown on field 2, picked as pick."""
    field = {"field": 2, "value": shown, "file": None, "unfilled": None}
    return filled_result().model_copy(update={"output": {"fields": [*FILLED, field], "error": None,
                                                   "unread_fields": [],
                                                   "choices": {"2": pick}}})  # fmt: skip


def filled_and_reviewed(tmp_path: Path, engine: Engine, application_id: int,
                         *results: AgentResult) -> tuple[Chrome, dict[str, Any]]:  # fmt: skip
    """Plan and fill the application with results, then read its review."""
    backend = Chrome(*results, during=opens_its_tab(engine))
    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()
    return backend, review
