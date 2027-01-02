"""An adapted intro refused for a word or a number found neither in the CV nor in its facts is asked
once more, with its refused words; refused again, the CV keeps its contract's intro and a warning
says so until the CV is tailored again or the candidate writes their own (#1593).

Paths covered: Drafting's tailoring, the click's, a retry click, « Rouvrir », a second run that
fails or is ended by a takeover, the fill's render, the candidate's edit, kept or refused."""

import json
import logging
from pathlib import Path
from typing import Any

import pytest
import yaml
from chrome_reading import get_application
from code_filling import URL, post_form, start_code_fill
from cv_correcting import application_url, served_cv
from cv_tailoring import (
    BULLETS,
    CONTRACT_INTRO,
    INTRO,
    cv_application,
    cv_change,
    cv_changes,
    drafted,
    flat_text,
    tailored_cv,
)
from cv_tailoring import data_dir as data_dir  # fixture
from early_cv_runs import FAILED, HEADLINE, TAILORED, TAILORING, Models, chrome_client
from pivoine_filling import filling_client
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentError, AgentResult, FailureKind, FakeBackend, Usage
from applai.models import AgentRun, Application
from applai.texts.cv_tailoring import AGENT, CV_TAILORING_MODEL
from applai.trace import UNEXPECTED

WARNING = "cv_intro_refused"
WORDS = "intro: holds a capitalized word or a number"
REORDER = cv_change("reorder", BULLETS, order=[2, 0, 1])
INVENTED = INTRO.replace("à Lyon", "chez Ortie").replace("120", "130")
MINE = "Ingénieure data, je bâtis des pipelines sûrs pour la logistique."


def _with_intro(intro: str | None, *changes: dict[str, Any], **more: Any) -> AgentResult:
    return tailored_cv(*changes, intro=intro, intro_facts=("F3",) if intro else (), **more)


REFUSED, RIGHT = _with_intro(INVENTED, REORDER), _with_intro(INTRO)


def _outcomes(engine: Engine) -> list[str]:
    """The tailoring's runs in the trace, in order."""
    with Session(engine) as session:
        runs = select(AgentRun.outcome).where(AgentRun.agent == AGENT).order_by(AgentRun.id)
        return list(session.scalars(runs))


def _kept(engine: Engine) -> list[tuple[str, str | None]]:
    return [(c.op, c.new_text if c.op == "intro" else None) for c in cv_changes(engine)]


def _filled(data_dir: Path, application_id: int) -> tuple[str, str | None, str | None]:
    """Accept the CV's changes and check the answers: the served CV's text, and the warning
    Correct's draft gave before, and the review's after."""
    with filling_client(data_dir) as client:
        draft = client.get(application_url(application_id, "/draft")).json()
        for change in draft["cv_changes"]:
            url = application_url(application_id, f"/cv/changes/{change['id']}")
            assert client.post(url, json={"decision": "accept"}).status_code == 200
        assert client.post(application_url(application_id, "/answers-checked")).status_code == 204
        text = flat_text(served_cv(client, application_id))
        review = client.get(application_url(application_id, "/review")).json()
    return text, draft["cv_warning"], review["cv_warning"]


def test_an_intro_refused_for_its_words_is_asked_once_more_with_them_and_the_right_one_is_kept(
    engine: Engine, data_dir: Path, caplog: pytest.LogCaptureFixture
):
    caplog.set_level(logging.DEBUG)
    backend = FakeBackend([REFUSED, RIGHT])

    application_id = drafted(engine, data_dir, backend=backend)

    first, second = (json.loads(spec.input) for spec in backend.specs)
    assert second.pop("refused_intro") == {"text": INVENTED, "words": ["130", "Ortie"]}
    assert second == first
    assert "refused_intro" in backend.specs[1].system_prompt
    assert "refused_intro" not in backend.specs[0].system_prompt
    refused, kept = _outcomes(engine)
    assert refused.startswith("refused: ") and WORDS in refused and kept == "ok"
    assert all(word not in refused + caplog.text for word in ("Ortie", "130"))
    assert _kept(engine) == [("intro", INTRO), ("reorder", None)]
    text, draft, review = _filled(data_dir, application_id)
    assert "livraison de 120 entrepôts" in text and (draft, review) == (None, None)


def test_only_the_second_runs_intro_is_read(engine: Engine, data_dir: Path):
    other = cv_change("drop", f"{BULLETS}[1]")
    second = _with_intro(INTRO, other, headline="Stagiaire data", photo="with")

    application_id = drafted(engine, data_dir, REFUSED, second)

    application = cv_application(engine, application_id)
    assert (application.cv_headline, application.cv_photo) == (HEADLINE, "without")
    assert _kept(engine) == [("intro", INTRO), ("reorder", None)]
    assert _outcomes(engine)[1] == "ok"


@pytest.mark.parametrize(
    ("second", "outcome"),
    [
        (REFUSED, f"refused: {WORDS}"),
        (_with_intro(f"{INTRO} {INTRO}"), "refused: intro: longer than"),
        (tailored_cv(intro=INTRO), "refused: intro: cites no fact"),
        (_with_intro(None), "ok"),
        (AgentError(AGENT, FailureKind.TIMEOUT), "timeout"),
        (AgentError(AGENT, FailureKind.STOPPED), "stopped"),  # the candidate took over
        (RuntimeError("backend down"), UNEXPECTED),
        (AgentResult(output={}, usage=Usage(model=CV_TAILORING_MODEL)), "schema_mismatch"),
    ],
    ids=["words", "long", "no fact", "none", "timeout", "stopped", "error", "schema"],
)
def test_a_second_run_without_a_right_intro_keeps_the_contracts_and_the_rest_of_the_first(
    engine: Engine, data_dir: Path, second: AgentResult | Exception, outcome: str
):
    backend = FakeBackend([REFUSED, second, RIGHT])

    application_id = drafted(engine, data_dir, backend=backend)

    assert len(backend.specs) == 2  # no third run
    first, last = _outcomes(engine)
    assert WORDS in first and last.startswith(outcome) and "Ortie" not in first + last
    application = cv_application(engine, application_id)
    assert (application.state, application.draft_error) == ("drafted", None)
    assert (application.cv_headline, application.cv_photo) == (HEADLINE, "without")
    assert _kept(engine) == [("reorder", None)]
    text, draft, review = _filled(data_dir, application_id)
    assert CONTRACT_INTRO in text and HEADLINE in text and "Ortie" not in text
    assert (draft, review) == (WARNING, WARNING)  # the fill's render keeps it


def test_a_second_intro_over_one_page_is_refused_and_said(engine: Engine, data_dir: Path):
    _long_contract_intro(data_dir)
    second = _with_intro(" ".join(["données"] * 392) + ".")

    application_id = drafted(engine, data_dir, _with_intro("Ortie."), second)

    assert _outcomes(engine)[1] == "refused: intro: the CV would be over one page"
    assert _kept(engine) == []
    assert cv_application(engine, application_id).cv_warning == WARNING


def _long_contract_intro(data_dir: Path) -> None:
    """One page with it, two with 20 % more."""
    path = data_dir / "cv" / "cv_fr.yaml"
    source = yaml.safe_load(path.read_text(encoding="utf-8"))
    source["summary"] = " ".join(["données"] * 330) + "."
    path.write_text(yaml.safe_dump(source, allow_unicode=True), encoding="utf-8")


def test_a_first_intro_over_one_page_is_not_asked_again(engine: Engine, data_dir: Path):
    _long_contract_intro(data_dir)
    backend = FakeBackend([_with_intro(" ".join(["données"] * 392) + "."), RIGHT])

    application_id = drafted(engine, data_dir, backend=backend)

    assert len(backend.specs) == 1 and _kept(engine) == []
    assert _outcomes(engine) == ["refused: intro: the CV would be over one page"]
    assert cv_application(engine, application_id).cv_warning is None


@pytest.mark.parametrize(
    "first",
    [
        tailored_cv(intro=INVENTED),
        _with_intro(f"{INTRO} {INTRO}"),
        _with_intro(INTRO.replace(", dont", " \N{EM DASH} dont")),
        _with_intro(None),
    ],
    ids=["no fact", "long", "dash", "none"],
)
def test_an_intro_refused_for_another_reason_or_not_adapted_is_not_asked_again(
    engine: Engine, data_dir: Path, first: AgentResult
):
    backend = FakeBackend([first, RIGHT])

    application_id = drafted(engine, data_dir, backend=backend)

    assert len(backend.specs) == 1 and _kept(engine) == []
    assert cv_application(engine, application_id).cv_warning is None


def test_the_warning_hides_no_other_one(engine: Engine, data_dir: Path):
    first = _with_intro(INVENTED, REORDER, photo="unknown")
    application_id = drafted(engine, data_dir, first, REFUSED)
    source = data_dir / "cv" / "cv_fr.yaml"
    assert "Animation d'un atelier" in source.read_text()
    source.write_text(source.read_text().replace("Animation d'un atelier", "Animation d'ateliers"))

    _, draft, review = _filled(data_dir, application_id)
    with filling_client(data_dir) as client:  # a fill again renders it again
        assert client.post(application_url(application_id, "/fill")).status_code == 202
        again = client.get(application_url(application_id, "/review")).json()["cv_warning"]

    assert draft == WARNING
    assert review == again == f"cv_change_left_out: {WARNING}: cv_no_photo"


def test_reopening_says_a_second_refusal_too(engine: Engine, data_dir: Path):
    application_id = drafted(engine, data_dir, backend=FakeBackend([FAILED]))

    with filling_client(data_dir, REFUSED, REFUSED) as client:
        client.post(application_url(application_id, "/answers-checked"))
        assert client.post(application_url(application_id, "/reopen-answers")).status_code == 204
        draft = client.get(application_url(application_id, "/draft")).json()

    assert (draft["state"], draft["cv_headline"], draft["cv_warning"]) == (
        "drafted",
        HEADLINE,
        WARNING,
    )


def _copilot(data_dir: Path, *tailoring: AgentResult | Exception) -> tuple[Any, Models]:
    backend = Models(tailoring=list(tailoring))
    return chrome_client(data_dir, backend), backend


def test_a_click_tailoring_the_cv_again_clears_the_warning(scanned_engine: Engine, data_dir: Path):
    app, backend = _copilot(data_dir, REFUSED, REFUSED, TAILORED)

    with app as client:
        aid = start_code_fill(client)
        post_form(client, aid)
        before = get_application(scanned_engine, aid).cv_warning
        with Session(scanned_engine) as session, session.begin():  # applAI restarted meanwhile
            session.get_one(Application, aid).cv_error = "interrupted_tailoring"
        assert start_code_fill(client) == aid  # the retry

    after = get_application(scanned_engine, aid)
    assert (before, after.cv_warning, after.cv_error) == (WARNING, None, None)
    assert backend.names.count(TAILORING) == 3


@pytest.mark.parametrize("second", [RIGHT, REFUSED], ids=["right", "refused"])
def test_the_candidates_own_intro_wins_over_both_and_nothing_is_warned(
    scanned_engine: Engine, data_dir: Path, second: AgentResult
):
    app, _ = _copilot(data_dir, FAILED, REFUSED, second)

    with app as client:
        aid = start_code_fill(client)
        post_form(client, aid)  # the tailoring failed: the fill goes on untailored
        edited = client.post(application_url(aid, "/cv/intro"), json={"text": MINE})
        assert edited.status_code == 200, edited.text
        assert start_code_fill(client) == aid  # the retry
        text = flat_text(served_cv(client, aid))

    assert MINE in text and HEADLINE in text
    assert get_application(scanned_engine, aid).cv_warning is None


def test_an_intro_the_candidate_writes_clears_the_warning_and_a_refused_one_keeps_it(
    scanned_engine: Engine, data_dir: Path
):
    app, _ = _copilot(data_dir, REFUSED, REFUSED)

    with app as client:
        aid = start_code_fill(client)
        post_form(client, aid)
        long = client.post(application_url(aid, "/cv/intro"), json={"text": f"{MINE} " * 100})
        refused = get_application(scanned_engine, aid).cv_warning
        edited = client.post(application_url(aid, "/cv/intro"), json={"text": MINE})
        status = client.get("/api/browser/copilot", params={"url": URL}).json()

    assert (long.status_code, refused) == (409, WARNING)
    assert (edited.status_code, status["cv_intro"]) == (200, MINE)
    assert get_application(scanned_engine, aid).cv_warning is None
