"""Final validation lists the form_filler's choices (fill_choices) and the form gate refuses a
required choice it left blank, in the real app; the models are mocked, the hook is real."""

from pathlib import Path
from typing import Any

import yaml
from sqlalchemy import Engine
from test_form_filler import (  # type: ignore[import-not-found]
    CDI_ON_JOBTEASER,
    CHOOSING,
    CONTRACT,
    FILLED,
    HOW,
    PICKS,
    REMOTE,
    Chrome,
    _application,  # pyright: ignore[reportPrivateUsage]
    _choosing,  # pyright: ignore[reportPrivateUsage]
    _client,  # pyright: ignore[reportPrivateUsage]
    _filled,  # pyright: ignore[reportPrivateUsage]
    _fills,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _plan,  # pyright: ignore[reportPrivateUsage]
    opens_its_tab,
)
from test_form_filler import engine as engine  # type: ignore[import-not-found]  # fixture
from test_form_filler import profile as profile  # type: ignore[import-not-found]  # fixture

from applai.agents import AgentResult, Usage

REVIEWED = AgentResult(output={"problems": []},
                       usage=Usage(model="claude-sonnet-5-5", duration_ms=1))  # fmt: skip
# Each choice field as the page shows it once filled: Télétravail keeps the page's default.
SHOWN = [*FILLED, *({"field": i, "value": v, "file": None, "unfilled": None}
                    for i, v in ((2, "CDI"), (3, "JobTeaser"), (4, "Oui")))]  # fmt: skip
REMOTE_FACT = {"id": "F90", "text": "Wants to work from home two days a week.",
               "status": "validated", "diffusion": "anywhere"}  # fmt: skip


def _page(picks: dict[str, Any]) -> AgentResult:
    """The form_filler's run: the fields the page shows, and its picks."""
    return _filled().model_copy(update={"output": {"fields": SHOWN, "error": None,
                                                   "unread_fields": [],
                                                   "choices": picks}})  # fmt: skip


def _add_fact(data_dir: Path) -> None:
    """The candidate adds a fact to the profile."""
    path = data_dir / "profile.yaml"
    written = yaml.safe_load(path.read_text(encoding="utf-8"))
    written["facts"].append(REMOTE_FACT)
    path.write_text(yaml.safe_dump(written, allow_unicode=True, sort_keys=False), encoding="utf-8")


def _authorize(client: Any, application_id: int) -> Any:
    """« Tout est bon, envoyer » on the reviewed form."""
    return client.post(f"/api/applications/{application_id}/validate-and-authorize",
                       json={"state": "reviewed"})  # fmt: skip


def test_final_validation_lists_the_choices_made_and_the_choice_fields_left_blank(
    tmp_path: Path, engine: Engine
):
    application_id = _choosing(engine, **CDI_ON_JOBTEASER)
    backend = Chrome(_page(PICKS), REVIEWED, during=opens_its_tab(engine))

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    assert review["choices"] == [
        {"field": 2, "label": CONTRACT["label"], "options": ["CDI"],
         "rests_on": "offer.contract_type", "text": "permanent", "asked": None},
        {"field": 3, "label": HOW["label"], "options": ["JobTeaser"], "rests_on": "offer.source",
         "text": "JobTeaser", "asked": None},
        {"field": 4, "label": REMOTE["label"], "options": None, "rests_on": None, "text": None,
         "asked": REMOTE["options"]},  # required, left blank: asked (applai.form.choice_answers)
    ]  # fmt: skip


def test_a_required_choice_left_blank_is_refused_at_the_form_gate_until_a_fact_settles_it(
    tmp_path: Path, engine: Engine
):
    application_id = _choosing(engine, **CDI_ON_JOBTEASER)
    settled = {**PICKS, "4": {"options": ["Oui"], "rests_on": REMOTE_FACT["id"]}}
    backend = Chrome(_page(PICKS), REVIEWED, _page(settled), REVIEWED,
                     during=opens_its_tab(engine))  # fmt: skip

    with _client(tmp_path, backend) as client:
        _plan(client, application_id)
        _fills(client)
        blank = client.get(f"/api/applications/{application_id}/review").json()
        refused = _authorize(client, application_id)
        refused_at = _get(engine, application_id)
        _add_fact(tmp_path)
        resumed = client.post(f"/api/applications/{application_id}/fill-again").status_code
        _fills(client)
        settled_review = client.get(f"/api/applications/{application_id}/review").json()
        authorized = _authorize(client, application_id).status_code

    # The page shows « Oui », its default: still empty, as the form_filler picked nothing.
    assert blank["problems"] == [
        {"severity": "blocking", "field": REMOTE["label"], "message": "required_empty"}
    ]
    assert (refused.status_code, refused.json()["detail"]) == (409, "validation_required_empty")
    assert (refused_at.state, refused_at.send_authorized_at) == ("reviewed", None)
    assert (resumed, settled_review["problems"], authorized) == (204, [], 204)
    assert settled_review["choices"][2]["text"] == REMOTE_FACT["text"]
    assert _get(engine, application_id).state == "validated"


def test_an_application_filled_before_fill_choices_shows_no_list_and_no_new_problem(
    tmp_path: Path, engine: Engine
):
    application_id = _application(
        engine, state="filled", form_fields=CHOOSING, fill_plan=[], filled_fields=SHOWN
    )  # its choices made by the plan, unkept
    backend = Chrome(REVIEWED)

    with _client(tmp_path, backend) as client:
        reviewed = client.post(f"/api/applications/{application_id}/review").status_code
        review = client.get(f"/api/applications/{application_id}/review").json()

    assert (reviewed, review["state"], review["problems"]) == (202, "reviewed", [])
    assert review["choices"] is None
