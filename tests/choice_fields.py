"""A form with choice fields (select, radio) the form_filler picks an option of, and the picks."""

from typing import Any

from chrome_filling import NOW, filled_result
from sqlalchemy import Engine, update
from sqlalchemy.orm import Session
from test_form_reader import (  # type: ignore[import-not-found]
    CV,
    NAME,
    _application,  # pyright: ignore[reportPrivateUsage]
)

from applai.agents import AgentResult
from applai.models import Application, Offer

CONTRACT: dict[str, Any] = {"label": "Contrat souhaité", "type": "select", "required": True,
                            "options": ["CDI", "CDD", "Stage"]}  # fmt: skip

HOW = {**CONTRACT, "label": "Où avez-vous vu l'offre ?", "options": ["LinkedIn", "JobTeaser"]}
REMOTE = {**CONTRACT, "label": "Télétravail", "type": "radio", "options": ["Oui", "Non"]}
CHOOSING = [NAME, CV, CONTRACT, HOW, REMOTE]  # choice fields 2, 3 and 4
BLANK = {"options": None, "rests_on": None}  # no fact settles it
PICKS = {"2": {"options": ["CDI"], "rests_on": "offer.contract_type"},
         "3": {"options": ["JobTeaser"], "rests_on": "offer.source"}, "4": BLANK}  # fmt: skip
CDI_ON_JOBTEASER = {"contract": "CDI", "source": "alert_jobteaser"}


def choosing_application(engine: Engine, **offer: Any) -> int:
    """A planned application of the offer whose form has choice fields 2, 3 and 4."""
    application_id = _application(engine, state="answers_checked", read_in_chrome_at=NOW,
                                  form_fields=CHOOSING)  # fmt: skip
    with Session(engine) as session, session.begin():
        offer_id = session.get_one(Application, application_id).offer_id
        session.execute(update(Offer).where(Offer.id == offer_id).values(**offer))
    return application_id


def chose_picks(picks: dict[str, Any]) -> AgentResult:
    return filled_result().model_copy(
        update={"output": {**filled_result().output, "choices": picks}}
    )
