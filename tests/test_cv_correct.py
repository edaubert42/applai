"""The candidate accepts, edits or rejects each CV change with the answers (texts.correct)."""

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session
from test_cv_tailoring import (  # type: ignore[import-not-found]
    BULLETS,
    CONTRACT_INTRO,
    FORECAST,
    INTRO,
    TITLE_45,
    TITLE_46,
    WIDE,
    _change,  # pyright: ignore[reportPrivateUsage]
    _changes,  # pyright: ignore[reportPrivateUsage]
    _drafted,  # pyright: ignore[reportPrivateUsage]
    _images,  # pyright: ignore[reportPrivateUsage]
    _tailored,  # pyright: ignore[reportPrivateUsage]
    _text,  # pyright: ignore[reportPrivateUsage]
)
from test_cv_tailoring import data_dir as data_dir  # type: ignore[import-not-found]  # fixture
from test_cv_tailoring import engine as engine  # type: ignore[import-not-found]  # fixture
from test_filling import _client  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]
from test_filling_cv import _headline  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.models import Application, Label

REWORD = _change("reword", f"{BULLETS}[2]", text=FORECAST, facts=("F3",))
REORDER = _change("reorder", BULLETS, order=[2, 0, 1])
DROP = _change("drop", f"{BULLETS}[1]")
LONG = _change("reword", f"{BULLETS}[0]", text=" ".join(["données"] * 900) + ".", facts=("F3",))


def _url(application_id: int, tail: str = "") -> str:
    return f"/api/applications/{application_id}{tail}"


def _decide(client: TestClient, application_id: int, change: int, **body: Any) -> Any:
    return client.post(_url(application_id, f"/cv/changes/{change}"), json=body)


def _checked(client: TestClient, application_id: int) -> int:
    return client.post(_url(application_id, "/answers-checked")).status_code


def _cv(client: TestClient, application_id: int) -> bytes:
    return client.get(f"/api/applications/{application_id}/files/cv").content


def test_the_draft_lists_the_cv_changes_the_headline_and_the_photo_choice(
    engine: Engine, data_dir: Path
):
    application_id = _drafted(engine, data_dir, _tailored(REORDER, REWORD, DROP, photo="with"))

    with _client(data_dir) as client:
        draft = client.get(_url(application_id, "/draft")).json()

    assert draft["cv_headline"] == "Analytics engineer"
    assert draft["cv_photo"] == "with" and draft["cv_photo_reason"] == "La règle du profil."
    reorder, reword, drop = draft["cv_changes"]
    assert (reorder["op"], reorder["status"], reorder["path"]) == ("reorder", "pending", BULLETS)
    assert reorder["old_items"][0] != reorder["new_items"][0]
    assert reorder["new_items"][0].startswith("Animation")
    assert (reword["op"], reword["new_text"]) == ("reword", FORECAST)
    assert reword["old_text"].startswith("Animation d'un atelier")
    assert [fact["id"] for fact in reword["facts"]] == ["F3"]
    assert "120 warehouses" in reword["facts"][0]["text"]
    assert (drop["op"], drop["new_text"], drop["facts"]) == ("drop", None, [])


def test_a_rejected_reword_is_not_in_the_served_pdf_and_an_edited_headline_is(
    engine: Engine, data_dir: Path
):
    application_id = _drafted(engine, data_dir, _tailored(REWORD))

    with _client(data_dir) as client:
        [reword] = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        rejected = _decide(client, application_id, reword["id"], decision="reject", reason="Faux.")
        edited = client.post(_url(application_id, "/cv/headline"), json={"text": "Analytics lead"})
        assert (rejected.status_code, edited.status_code) == (200, 200)
        assert rejected.json()["status"] == "rejected"
        assert _checked(client, application_id) == 204
        pdf = _text(_cv(client, application_id))

    assert "Prévision des délais" not in pdf and "Animation" in pdf
    assert "Analytics lead" in pdf and "Analytics engineer" not in pdf
    assert _headline("fr", "permanent") not in pdf


def test_an_edited_reword_is_served_with_the_candidates_text(engine: Engine, data_dir: Path):
    application_id = _drafted(engine, data_dir, _tailored(REWORD))
    text = "Prévision des livraisons de 120 entrepôts."

    with _client(data_dir) as client:
        [reword] = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        edited = _decide(client, application_id, reword["id"], decision="edit", text=text)
        assert (edited.json()["status"], edited.json()["edited_text"]) == ("edited", text)
        assert edited.json()["new_text"] == FORECAST  # as drafted, for the diff
        assert _checked(client, application_id) == 204
        pdf = _text(_cv(client, application_id))

    assert text in pdf and FORECAST not in pdf


def test_the_move_to_answers_checked_is_refused_while_a_change_is_pending(
    engine: Engine, data_dir: Path
):
    application_id = _drafted(engine, data_dir, _tailored(REWORD, DROP))

    with _client(data_dir) as client:
        first, _ = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        _decide(client, application_id, first["id"], decision="accept")
        refused = client.post(_url(application_id, "/answers-checked"))
        assert refused.status_code == 409 and "CV" in refused.json()["detail"]
        assert client.get(_url(application_id, "/draft")).json()["state"] == "drafted"
        draft = client.get(_url(application_id, "/draft")).json()
        _decide(
            client, application_id, draft["cv_changes"][1]["id"], decision="reject", reason="Non."
        )
        assert _checked(client, application_id) == 204


def test_the_photo_switched_to_without_leaves_no_image_in_the_pdf(engine: Engine, data_dir: Path):
    application_id = _drafted(engine, data_dir, _tailored(photo="with"))

    with _client(data_dir) as client:
        switched = client.post(_url(application_id, "/cv/photo"), json={"photo": "without"})
        assert switched.status_code == 200 and switched.json()["cv_photo"] == "without"
        assert _checked(client, application_id) == 204
        pdf = _cv(client, application_id)

    assert _images(pdf) == 0
    with Session(engine) as session:
        assert session.get_one(Application, application_id).cv_photo == "without"


def test_a_cv_over_one_page_with_the_candidates_choices_fails_filling_and_says_so(
    engine: Engine, data_dir: Path
):
    application_id = _drafted(engine, data_dir, _tailored(LONG))

    with _client(data_dir) as client:
        [long] = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        _decide(client, application_id, long["id"], decision="accept")
        assert _checked(client, application_id) == 204
        assert client.get(_url(application_id, "/review")).status_code == 200

    with Session(engine) as session:
        application = session.get_one(Application, application_id)
        assert application.state == "answers_checked" and application.fill_plan is None
        assert application.fill_error == "cv_over_one_page"


def test_each_decision_is_a_label_and_a_reject_needs_its_reason(engine: Engine, data_dir: Path):
    application_id = _drafted(engine, data_dir, _tailored(REWORD, DROP))

    with _client(data_dir) as client:
        reword, drop = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        assert _decide(client, application_id, reword["id"], decision="reject").status_code == 422
        assert (
            _decide(client, application_id, drop["id"], decision="edit", text="Rien.").status_code
            == 409
        )  # only a reword has a text
        assert (
            _decide(
                client,
                application_id,
                reword["id"],
                decision="edit",
                text="Prévision des livraisons.",
                reason="Plus court.",
            ).status_code
            == 200
        )
        assert _decide(client, application_id, drop["id"], decision="accept").status_code == 200
        assert _decide(client, application_id, 999, decision="accept").status_code == 404

    with Session(engine) as session:
        labels = list(session.scalars(select(Label).order_by(Label.id)))
    assert [(label.level, label.decision, label.correction) for label in labels] == [
        ("cv", "edited", True), ("cv", "accepted", False),
    ]  # fmt: skip
    assert labels[0].note == "Plus court." and labels[0].diff
    assert [c.status for c in _changes(engine)] == ["edited", "accepted"]


def test_the_draft_shows_the_intro_before_and_after_and_rejecting_it_serves_the_contracts(
    engine: Engine, data_dir: Path
):
    application_id = _drafted(engine, data_dir, _tailored(intro=INTRO, intro_facts=("F3",)))

    with _client(data_dir) as client:
        [intro] = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        assert (intro["op"], intro["old_text"], intro["new_text"]) == (
            "intro", CONTRACT_INTRO, INTRO,
        )  # fmt: skip
        assert [fact["id"] for fact in intro["facts"]] == ["F3"]
        edited = _decide(client, application_id, intro["id"], decision="edit", text="Data lead.")
        assert edited.status_code == 200 and edited.json()["edited_text"] == "Data lead."
        _decide(client, application_id, intro["id"], decision="reject", reason="La mienne.")
        assert _checked(client, application_id) == 204
        pdf = _text(_cv(client, application_id))

    assert "réduit de 40" in pdf and "120 entrepôts" not in pdf and "Data lead." not in pdf


def test_an_edited_intro_over_one_page_falls_back_to_the_contracts_and_says_so(
    engine: Engine, data_dir: Path
):
    application_id = _drafted(engine, data_dir, _tailored(intro=INTRO, intro_facts=("F3",)))
    long = " ".join(["données"] * 900) + "."

    with _client(data_dir) as client:
        [intro] = client.get(_url(application_id, "/draft")).json()["cv_changes"]
        _decide(client, application_id, intro["id"], decision="edit", text=long)
        assert _checked(client, application_id) == 204
        pdf = _cv(client, application_id)
        review = client.get(_url(application_id, "/review")).json()

    assert "réduit de 40" in _text(pdf) and "données données" not in _text(pdf)
    assert review["cv_warning"] == "cv_intro_over_one_page"
    with Session(engine) as session:
        assert session.get_one(Application, application_id).fill_error is None


@pytest.mark.parametrize(
    "headline", ["Data engineer H/F", "Data engineer CDI", "Pivoine Analytics engineer"]
)
def test_a_headline_that_holds_two_forms_a_contract_or_the_company_is_refused(
    engine: Engine, data_dir: Path, headline: str
):
    application_id = _drafted(engine, data_dir, _tailored())

    with _client(data_dir) as client:
        refused = client.post(_url(application_id, "/cv/headline"), json={"text": headline})

    assert refused.status_code == 409
    with Session(engine) as session:
        assert session.get_one(Application, application_id).cv_headline == "Analytics engineer"


def _labels(engine: Engine) -> int:
    with Session(engine) as session:
        return len(list(session.scalars(select(Label))))


@pytest.mark.parametrize(("headline", "message"), [
    (TITLE_46, "The headline over 45 characters."),
    (WIDE, "The headline takes two lines on the CV's title line: shorten it."),
])  # fmt: skip
def test_an_edited_headline_over_45_characters_or_on_two_lines_is_refused_with_a_message(
    engine: Engine, data_dir: Path, headline: str, message: str
):
    application_id = _drafted(engine, data_dir, _tailored(photo="with"), contract="Stage")

    with _client(data_dir) as client:
        refused = client.post(_url(application_id, "/cv/headline"), json={"text": headline})
        kept = client.post(_url(application_id, "/cv/headline"), json={"text": TITLE_45})

    assert (refused.status_code, refused.json()["detail"]) == (409, message)
    assert kept.status_code == 200 and kept.json()["cv_headline"] == TITLE_45
    assert _labels(engine) == 1  # the refused edit recorded nothing


def test_an_edited_headline_that_cannot_be_checked_is_refused_and_saving_again_is_safe(
    engine: Engine, data_dir: Path, monkeypatch: pytest.MonkeyPatch
):
    application_id = _drafted(engine, data_dir, _tailored(), contract="Stage")

    def broken(*args: Any, **kwargs: Any) -> Any:
        raise OSError("renderer down")

    with _client(data_dir) as client:
        monkeypatch.setattr("applai.texts.cv_tailoring.render_cv", broken)
        refused = client.post(_url(application_id, "/cv/headline"), json={"text": "Data lead"})
        assert _labels(engine) == 0  # the refused edit recorded nothing
        monkeypatch.undo()
        again = client.post(_url(application_id, "/cv/headline"), json={"text": "Data lead"})

    assert refused.status_code == 409
    assert refused.json()["detail"] == "The headline could not be checked on the CV: try again."
    assert again.status_code == 200 and again.json()["cv_headline"] == "Data lead"
    assert _labels(engine) == 1
