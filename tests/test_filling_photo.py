"""Filling attaches the candidate's photo (cv/photo.jpg) to a file field labeled « Photo » (#921).
The real app, SQLite and hook; the models are mocked."""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from chrome_filling import CV_NAME, ask_for_fills, fill_client, opens_its_tab, plan_fill
from chrome_reading import CV, NAME, Chrome, add_application, get_application
from chrome_reading import engine as engine  # fixture
from sqlalchemy import Engine

from applai.agents import AgentResult, Usage
from applai.form.code_fields import by_code
from applai.profile import load_profile
from applai.texts.draft.fields import drafted_fields

PHOTO: dict[str, Any] = {"label": "Photo", "type": "file", "required": False, "options": []}
PHOTO_NAME = "Photo_Jeanne_Dupont.jpg"
JPEG = b"\xff\xd8\xff the fictional candidate's photo"
USAGE = Usage(model="claude-sonnet-5-5", duration_ms=1, cost_usd=0.01)
NO_PROBLEM = AgentResult(output={"problems": []}, usage=USAGE)


pytestmark = pytest.mark.usefixtures("profile_with_cv")


def _photo(tmp_path: Path) -> None:
    (tmp_path / "cv").mkdir(exist_ok=True)
    (tmp_path / "cv" / "photo.jpg").write_bytes(JPEG)


def _checked(engine: Engine, fields: list[dict[str, Any]]) -> int:
    read_at = datetime.now(UTC).replace(tzinfo=None)
    return add_application(engine, state="answers_checked", form_fields=fields,
                        read_in_chrome_at=read_at)  # fmt: skip


def _filled(photo: list[str], unfilled: str | None = None) -> AgentResult:
    """The form_filler's run on [name, photo, CV]: the files each file field holds."""
    fields = [{"field": 0, "value": "Jeanne Dupont", "file": None, "unfilled": None},
              {"field": 1, "value": None, "file": photo, "unfilled": unfilled},
              {"field": 2, "value": None, "file": [CV_NAME], "unfilled": None}]  # fmt: skip
    return AgentResult(output={"fields": fields, "error": None, "unread_fields": []}, usage=USAGE)


def _attached(spec_input: str) -> list[tuple[int, str]]:
    actions = json.loads(spec_input)["actions"]
    return [(a["field"], Path(a["value"]).name) for a in actions if a["kind"] == "attach"]


def test_a_photo_field_gets_the_photo_attached_and_the_review_shows_the_file_on_it(
    tmp_path: Path, engine: Engine
):
    _photo(tmp_path)
    application_id = _checked(engine, [NAME, PHOTO, CV])
    backend = Chrome(_filled([PHOTO_NAME]), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        plan = get_application(engine, application_id).fill_plan
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    assert get_application(engine, application_id).fill_error is None
    [filler, _] = backend.specs
    assert [(a["field"], a["kind"], a["value"]) for a in plan or [] if a["kind"] == "attach"] == [
        (1, "attach", "photo"), (2, "attach", "cv")]  # fmt: skip
    assert _attached(filler.input) == [(1, PHOTO_NAME), (2, CV_NAME)]
    assert backend.hooks[0]["readable"] == [f"uploads/{CV_NAME}", f"uploads/{PHOTO_NAME}"]
    assert review["fields"][1]["file"] == [PHOTO_NAME]
    assert (review["state"], review["problems"]) == ("reviewed", [])


def test_a_photo_field_is_neither_the_cv_nor_the_cover_letters_field(tmp_path: Path):
    _photo(tmp_path)
    profile = load_profile(tmp_path)
    forms = [[NAME, PHOTO, CV], [NAME, PHOTO, {**CV, "label": "Document"}], [NAME, PHOTO]]

    planned = [[(a.field, a.value) for a in by_code(form, {}, profile, True, photo=True)
                if a.kind == "attach"] for form in forms]  # fmt: skip

    assert planned == [[(1, "photo"), (2, "cv")], [(1, "photo"), (2, "cv")], [(1, "photo")]]
    assert [drafted_fields(form)[1] for form in forms] == [None, None, None]  # no letter takes it


def _attached_by_code(tmp_path: Path, form: list[dict[str, Any]]) -> list[tuple[int, Any]]:
    _photo(tmp_path)
    actions = by_code(form, {}, load_profile(tmp_path), True, photo=True)
    return [(a.field, a.value) for a in actions if a.kind == "attach"]


@pytest.mark.parametrize(
    "label",
    [
        "Chargez une photo de profil",
        "Photo de profil",
        "Profile image",
        "Upload your profile picture",
    ],
)
def test_a_profile_photo_field_gets_the_photo_never_the_cover_letter(tmp_path: Path, label: str):
    form = [NAME, {**PHOTO, "label": label}, CV]

    assert drafted_fields(form)[1] is None
    assert _attached_by_code(tmp_path, form) == [(1, "photo"), (2, "cv")]


@pytest.mark.parametrize("label", ["Pièce d'identité avec photo", "Image du projet"])
def test_a_file_field_that_only_mentions_a_photo_never_gets_the_candidates_photo(
    tmp_path: Path, label: str
):
    form = [NAME, {**PHOTO, "label": label}, CV]

    assert _attached_by_code(tmp_path, form) == [(2, "cv")]


@pytest.mark.parametrize("label", ["CV avec photo de profil", "Resume (no profile picture)"])
def test_a_cv_field_that_mentions_a_profile_photo_gets_the_cv(tmp_path: Path, label: str):
    form = [NAME, {**CV, "label": label}, {**PHOTO, "label": "Profile image"}]

    assert drafted_fields(form)[1] is None
    assert _attached_by_code(tmp_path, form) == [(1, "cv"), (2, "photo")]


def test_a_letter_field_that_mentions_a_profile_photo_gets_the_letter():
    letter = {**PHOTO, "label": "Lettre de motivation (sans photo de profil)"}

    assert drafted_fields([NAME, CV, letter])[1] == 2


def test_a_photo_field_without_the_photo_file_is_left_unfilled_with_a_reason_and_the_fill_goes_on(
    tmp_path: Path, engine: Engine
):
    application_id = _checked(engine, [NAME, PHOTO, CV])
    backend = Chrome(_filled([]), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        ask_for_fills(client)
        review = client.get(f"/api/applications/{application_id}/review").json()

    [filler, _] = backend.specs
    assert _attached(filler.input) == [(2, CV_NAME)]
    assert get_application(engine, application_id).fill_error is None
    assert (review["state"], review["fields"][1]["file"]) == ("reviewed", [])
    assert review["fields"][1]["unfilled"] == "Pas de photo : cv/photo.jpg est absent."
    assert review["problems"] == []  # optional: nothing blocks


def test_a_photo_removed_after_the_plan_fails_the_fill_where_the_owner_sees_it_and_moves_nothing(
    tmp_path: Path, engine: Engine
):
    _photo(tmp_path)
    application_id = _checked(engine, [NAME, PHOTO, CV])
    backend = Chrome(_filled([PHOTO_NAME]), NO_PROBLEM, during=opens_its_tab(engine))

    with fill_client(tmp_path, backend) as client:
        plan_fill(client, application_id)
        (tmp_path / "cv" / "photo.jpg").unlink()
        ask_for_fills(client)
        planned = get_application(engine, application_id)
        _photo(tmp_path)  # restored: a retry plans and fills it once
        plan_fill(client, application_id)
        ask_for_fills(client)

    assert (planned.state, planned.fill_error, planned.filled_fields) == (
        "answers_checked", "fill_agent_failed", None)  # fmt: skip
    assert len(backend.hooks) == 1  # the failed attempt ran no agent
    assert get_application(engine, application_id).state == "reviewed"


def test_the_photo_is_served_as_the_cv_is_and_404_when_the_plan_attaches_none(
    tmp_path: Path, engine: Engine
):
    _photo(tmp_path)
    with_photo = _checked(engine, [NAME, PHOTO, CV])
    without = _checked(engine, [NAME, CV])

    with fill_client(tmp_path, Chrome()) as client:
        plan_fill(client, with_photo)
        plan_fill(client, without)
        served = client.get(f"/api/applications/{with_photo}/files/photo")
        refused = client.get(f"/api/applications/{without}/files/photo")

    assert (served.status_code, served.content) == (200, JPEG)
    assert served.headers["content-type"] == "image/jpeg"
    assert PHOTO_NAME in served.headers["content-disposition"]
    assert refused.status_code == 404
