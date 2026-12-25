"""applai retriage reads the triaged offers' pages again and triages them again."""

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx2
import pytest
import yaml
from demo_profile import write_profile_without_cv_sources
from helpers import stored_offer_and_triage
from sqlalchemy import update
from sqlalchemy.orm import Session

from applai.agents import (
    AgentError,
    AgentResult,
    AgentRunner,
    AgentSpec,
    FailureKind,
    FakeBackend,
    Usage,
)
from applai.cli import main
from applai.database import open_database
from applai.models import AgentRun, Offer, Triage
from applai.offers.triage import TRIAGE_MODEL

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
OLD_TEXT = "Pivoine Analytics recrute un data engineer."
NEW_TEXT = "Pivoine Analytics recrute un data engineer. Profil recherché: 5 ans. Hybride."
TAGS: dict[str, Any] = {
    tag: None for tag in ("location", "work_mode", "contract", "experience", "salary")
}
CARD: dict[str, Any] = {
    "score": 81, "tags": TAGS, "about": "Pivoine, des pipelines.", "mission": ["SQL", "Python"],
    "pros": [{"text": "Data", "topic": "job"}], "cons": [], "fixed_term_months": None,
    "work_mode": None, "years_required": None, "contract": "cdi", "seniority": None,
    "hands_on": None, "sells": None, "trains": None, "ai_core": None,
}  # fmt: skip
# A card triaged before #779: « Non précisé » tags, pros as strings, no topic.
OLD_CARD: dict[str, Any] = {
    "tags": {tag: {"text": "Non précisé", "verdict": "?"} for tag in TAGS},
    "about": "Pivoine.", "mission": ["SQL", "Python"], "pros": ["Data"], "cons": [],
}  # fmt: skip


def _url(name: str, host: str = "jobs.example.org") -> str:
    return f"https://{host}/{name}"


class Setup:
    """A data directory, the pages the network serves and the model's answers."""

    def __init__(self, root: Path) -> None:
        write_profile_without_cv_sources(root)
        self.root = root
        self.fetched: list[str] = []  # the URLs the network was asked for
        self.pages: dict[str, int] = {}  # the status each URL answers, 404 for the others
        self.texts: dict[str, str] = {}  # what a page says, NEW_TEXT for the others
        self.bodies: dict[str, str] = {}  # what a URL answers as it is, with a 200
        self.backend = FakeBackend([])

        def serve(request: httpx2.Request) -> httpx2.Response:
            self.fetched.append(str(request.url))
            if str(request.url) in self.bodies:
                return httpx2.Response(200, text=self.bodies[str(request.url)])
            status = self.pages.get(str(request.url), 404)
            return httpx2.Response(
                status, text=f"<main>{self.texts.get(str(request.url), NEW_TEXT)}</main>"
            )

        self.http = httpx2.Client(transport=httpx2.MockTransport(serve))

    def answer(
        self,
        *scores: int,
        contract: str = "cdi",
        seniority: str | None = None,
        hands_on: bool | None = None,
        sells: bool | None = None,
        trains: bool | None = None,
    ) -> None:
        usage = Usage(model=TRIAGE_MODEL, input_tokens=900, output_tokens=300, cost_usd=0.004)
        card = CARD | {
            "contract": contract,
            "seniority": seniority,
            "hands_on": hands_on,
            "sells": sells,
            "trains": trains,
        }
        self.backend._results.extend(  # pyright: ignore[reportPrivateUsage]
            AgentResult(output=card | {"score": score}, usage=usage) for score in scores
        )

    def fail(self) -> None:
        self.backend._results.append(  # pyright: ignore[reportPrivateUsage]
            AgentError("triage", FailureKind.TIMEOUT)
        )

    def offer(self, url: str, state: str = "triaged", **fields: object) -> int:
        """An offer with a card scoring 40 and a text that lacks what its page now shows."""
        engine = open_database(self.root)
        fields = {"description": OLD_TEXT} | fields
        with Session(engine) as s, s.begin():
            s.add(offer := Offer(user_id=1, url=url, title="Data engineer", state=state,
                                 company="Pivoine Analytics", **fields))  # fmt: skip
            s.flush()
            s.add(run := AgentRun(user_id=1, offer_id=offer.id, agent="triage", cost_usd=0.5,
                                  model=TRIAGE_MODEL, started_at=datetime(2026, 11, 20, 9),
                                  duration_ms=1, outcome="ok"))  # fmt: skip
            s.flush()
            s.add(Triage(user_id=1, offer_id=offer.id, agent_run_id=run.id, score=40,
                         **OLD_CARD))  # fmt: skip
            offer_id = offer.id
        engine.dispose()
        return offer_id

    def stored(self, offer_id: int) -> tuple[Offer, Triage]:
        return stored_offer_and_triage(self.root, offer_id)

    def retriage(self, *options: str) -> None:
        main(["retriage", *options], http=self.http, runner=AgentRunner(self.backend))


@pytest.fixture
def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    return Setup(tmp_path)


@pytest.mark.parametrize("state", ["triaged", "later"])
def test_a_triaged_or_later_offer_gets_the_new_text_and_a_new_card_and_keeps_its_state(
    setup: Setup, state: str
):
    offer_id = setup.offer(_url("1"), state)
    setup.pages[_url("1")] = 200
    setup.answer(77)

    setup.retriage()

    offer, triage = setup.stored(offer_id)
    assert (offer.state, offer.description, triage.score) == (state, NEW_TEXT, 77)
    assert NEW_TEXT in setup.backend.specs[0].input


def test_a_to_do_old_workflow_offer_is_triaged_again_but_a_sent_one_is_not(setup: Setup):
    (setup.root / "notion.yaml").write_text(
        'database_id: "11111111111111111111111111111111"\n'
        "properties: {url: Lien, title: Poste, company: Entreprise, status: Statut}\n"
        "sent_status: Postulé\n",
        encoding="utf-8",
    )
    to_do = setup.offer(_url("1"), origin="old_workflow", notion_status="À faire")
    sent = setup.offer(_url("2"), origin="old_workflow", notion_status="Postulé")
    setup.pages |= {_url("1"): 200, _url("2"): 200}
    setup.answer(77)

    setup.retriage()

    assert setup.stored(to_do)[1].score == 77
    assert setup.stored(sent)[1].score == 40
    assert setup.fetched == [_url("1")]


def test_a_page_saying_the_offer_is_closed_sets_it_aside_instead_of_triaging_it_again(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    closed, open_one = setup.offer(_url("1")), setup.offer(_url("2"), "later")
    setup.pages |= {_url("1"): 200, _url("2"): 200}
    setup.texts[_url("1")] = f"{NEW_TEXT} Cette offre a expiré."
    setup.answer(77)

    setup.retriage()

    offer, triage = setup.stored(closed)
    assert (offer.state, offer.screened_rule, triage.score) == ("screened_out", "closed", 40)
    assert offer.closed_at is not None
    assert setup.stored(open_one)[0].state == "later"
    assert len(setup.backend.specs) == 1  # only the open offer was triaged again
    assert "1 triaged again, 0 skipped, 0 failed, 1 closed" in capsys.readouterr().out


LONG_TEXT = "Pivoine Analytics relie les catalogues des bibliothèques. " * 3


def test_short_text_triages_only_the_offers_whose_text_got_longer(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    urls = [_url(name) for name in ("longer", "same", "long")]
    texts = ("Court.", LONG_TEXT, "x" * 1000)
    ids = [setup.offer(url, description=text) for url, text in zip(urls, texts, strict=True)]
    ids.append(setup.offer(_url("1", "apply.workable.com")))
    setup.pages |= dict.fromkeys(urls, 200)
    setup.texts |= {urls[0]: LONG_TEXT, urls[1]: LONG_TEXT.strip()}
    setup.answer(77)

    setup.retriage("--short-text")
    setup.retriage("--short-text")

    assert [setup.stored(offer_id)[1].score for offer_id in ids] == [77, 40, 40, 40]
    assert len(setup.backend.specs) == 1 and urls[2] not in setup.fetched
    printed = capsys.readouterr().out
    assert "1 triaged again, 2 skipped, 0 failed" in printed
    assert "0 triaged again, 3 skipped, 0 failed" in printed


@pytest.mark.parametrize("options", [[], ["--short-text"]])
def test_a_failing_ats_api_keeps_the_longer_text_until_a_retry_reads_it(
    setup: Setup, options: list[str]
):
    url = "https://job-boards.greenhouse.io/pivoine/jobs/41"
    api = "https://boards-api.greenhouse.io/v1/boards/pivoine/jobs/41"
    offer_id = setup.offer(url, description=LONG_TEXT)
    setup.pages[url], setup.texts[url] = 200, "Formulaire."

    setup.retriage(*options)

    offer = setup.stored(offer_id)[0]
    assert offer.description == LONG_TEXT
    assert offer.detail_error == "the offer's API answered HTTP 404"
    assert offer.detail_failed_at is not None and setup.backend.specs == []

    setup.bodies[api] = json.dumps({"content": LONG_TEXT * 2})
    setup.answer(77)
    setup.retriage(*options)

    offer, triage = setup.stored(offer_id)
    assert (triage.score, offer.detail_error, setup.fetched.count(api)) == (77, None, 2)


def test_two_overlapping_short_text_runs_keep_the_first_longer_text(setup: Setup):
    offer_id = setup.offer(_url("1"), description="Court.")
    setup.pages[_url("1")], setup.texts[_url("1")] = 200, LONG_TEXT
    setup.answer(71, 72)
    fake, started = setup.backend, list[int]()

    class SecondRunMeanwhile:
        def run(self, spec: AgentSpec) -> AgentResult:
            if not started:
                started.append(1)
                main(["retriage", "--short-text"], http=setup.http, runner=AgentRunner(fake))
            return fake.run(spec)

    main(["retriage", "--short-text"], http=setup.http, runner=AgentRunner(SecondRunMeanwhile()))

    offer, triage = setup.stored(offer_id)
    assert (offer.description, triage.score) == (LONG_TEXT.strip(), 71)


def test_an_accepted_offer_is_not_read_or_triaged_again(setup: Setup):
    offer_id = setup.offer(_url("1"), "accepted")
    setup.pages[_url("1")] = 200

    setup.retriage()

    offer, triage = setup.stored(offer_id)
    assert (offer.description, triage.score) == (OLD_TEXT, 40)
    assert (setup.fetched, setup.backend.specs) == ([], [])


def test_a_page_that_answers_404_is_failed_and_the_next_offer_is_still_triaged_again(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    broken, next_one = setup.offer(_url("1")), setup.offer(_url("2"))
    setup.pages[_url("2")] = 200
    setup.answer(77)

    setup.retriage()

    offer, triage = setup.stored(broken)
    assert (offer.description, triage.score) == (OLD_TEXT, 40)
    assert setup.stored(next_one)[1].score == 77
    printed = capsys.readouterr().out
    assert f"offer {broken}: the page answered HTTP 404" in printed
    assert "1 triaged again, 0 skipped, 1 failed" in printed


def test_an_offer_read_by_the_extension_or_linkedin_is_skipped_and_its_page_not_fetched(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    ids = [setup.offer(_url("1", "www.jobteaser.com")), setup.offer(_url("2", "fr.linkedin.com"))]
    setup.pages |= {_url("1", "www.jobteaser.com"): 200, _url("2", "fr.linkedin.com"): 200}

    setup.retriage()

    assert [setup.stored(offer_id)[0].description for offer_id in ids] == [OLD_TEXT] * 2
    assert (setup.fetched, setup.backend.specs) == ([], [])
    assert "0 triaged again, 2 skipped, 0 failed" in capsys.readouterr().out


def test_the_total_cost_of_the_new_runs_is_printed(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    for name in ("1", "2"):
        setup.offer(_url(name))
        setup.pages[_url(name)] = 200
    setup.answer(70, 71)

    setup.retriage()

    assert "cost: $0.0080" in capsys.readouterr().out  # the two new runs, not the old ones


MISSING_CONTRACT = "--missing-contract"


@pytest.mark.parametrize("state", ["triaged", "later"])
@pytest.mark.parametrize("host", ["jobs.example.org", "fr.linkedin.com"])
def test_an_offer_with_no_contract_is_triaged_again_from_its_stored_text_with_no_page_read(
    setup: Setup, state: str, host: str
):
    offer_id = setup.offer(_url("1", host), state, page_failures=2)
    setup.pages[_url("1", host)] = 200
    setup.answer(77, contract="cdi")

    setup.retriage(MISSING_CONTRACT)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, offer.contract, triage.score) == (state, "cdi", 77)
    assert (offer.description, offer.page_failures) == (OLD_TEXT, 2)  # no text was read
    assert setup.fetched == []
    assert OLD_TEXT in setup.backend.specs[0].input


@pytest.mark.parametrize(
    ("state", "fields"),
    [
        pytest.param("triaged", {"contract": "CDI"}, id="has a contract"),
        pytest.param("accepted", {}, id="accepted"),
        pytest.param("declined", {}, id="declined"),
        pytest.param("triaged", {"origin": "old_workflow"}, id="old workflow"),
        pytest.param("triaged", {"description": None}, id="no text"),
    ],
)
def test_an_offer_with_a_contract_a_decision_no_text_or_from_the_old_workflow_is_untouched(
    setup: Setup, state: str, fields: dict[str, object], capsys: pytest.CaptureFixture[str]
):
    offer_id = setup.offer(_url("1"), state, **fields)

    setup.retriage(MISSING_CONTRACT)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, triage.score) == (state, 40)
    assert setup.backend.specs == []
    assert "0 triaged again, 0 skipped, 0 failed." in capsys.readouterr().out


def test_a_triaged_offer_whose_contract_read_is_not_a_target_is_screened_out(setup: Setup):
    offer_id = setup.offer(_url("1"))
    setup.answer(77, contract="stage")  # the demo profile targets permanent and freelance

    setup.retriage(MISSING_CONTRACT)

    offer, _ = setup.stored(offer_id)
    assert (offer.state, offer.screened_rule, offer.contract) == (
        "screened_out",
        "contract",
        "stage",
    )


def test_a_triaged_offer_whose_new_text_seeks_a_confirmed_profile_is_screened_out(setup: Setup):
    offer_id = setup.offer(_url("1"))
    setup.answer(77, contract="cdi", seniority="confirmed")

    setup.retriage(MISSING_CONTRACT)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, offer.screened_rule, triage.score) == ("screened_out", "seniority", 77)


def test_a_triaged_offer_whose_new_text_only_manages_is_screened_out_if_hands_on_only(
    setup: Setup,
):
    path = setup.root / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["triage"]["hands_on_only"] = True
    path.write_text(yaml.safe_dump(profile, allow_unicode=True), encoding="utf-8")
    offer_id = setup.offer(_url("1"))
    setup.answer(77, contract="cdi", hands_on=False)

    setup.retriage(MISSING_CONTRACT)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, offer.screened_rule, triage.score) == ("screened_out", "hands_on", 77)


def test_a_failed_run_is_counted_with_its_error_the_next_is_triaged_and_a_rerun_is_safe(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    failing, next_one = setup.offer(_url("1")), setup.offer(_url("2"))
    setup.fail()
    setup.answer(77, contract="cdi")

    setup.retriage(MISSING_CONTRACT)

    offer, triage = setup.stored(failing)
    assert (offer.state, offer.contract, triage.score) == ("triaged", None, 40)
    assert setup.stored(next_one)[0].contract == "cdi"
    printed = capsys.readouterr().out
    assert f"offer {failing}: agent triage failed: timeout" in printed
    assert "1 triaged again, 0 skipped, 1 failed." in printed
    assert "cost: $0.0040" in printed

    setup.answer(78, contract="cdd")
    setup.retriage(MISSING_CONTRACT)  # only the failed one runs again

    assert len(setup.backend.specs) == 3
    assert OLD_TEXT in setup.backend.specs[2].input
    assert [setup.stored(offer_id)[0].contract for offer_id in (failing, next_one)] == [
        "cdd",
        "cdi",
    ]
    assert "1 triaged again, 0 skipped, 0 failed." in capsys.readouterr().out

    setup.retriage(MISSING_CONTRACT)  # every offer has a contract now: nothing runs

    assert len(setup.backend.specs) == 3
    assert "0 triaged again, 0 skipped, 0 failed." in capsys.readouterr().out


def test_an_offer_whose_text_changed_while_triage_ran_keeps_the_new_text_and_its_card(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    offer_id = setup.offer(_url("1"))
    setup.answer(77, contract="cdi")
    fake = setup.backend

    class TextReadMeanwhile:
        def run(self, spec: AgentSpec) -> AgentResult:
            engine = open_database(setup.root)
            with Session(engine) as s, s.begin():
                s.get_one(Offer, offer_id).description = NEW_TEXT
            engine.dispose()
            return fake.run(spec)

    main(["retriage", MISSING_CONTRACT], runner=AgentRunner(TextReadMeanwhile()))

    offer, triage = setup.stored(offer_id)
    assert (offer.description, offer.contract, triage.score) == (NEW_TEXT, None, 40)
    printed = capsys.readouterr().out
    assert f"offer {offer_id}: its text changed while Triage read it" in printed
    assert "0 triaged again, 0 skipped, 1 failed." in printed


def test_an_offer_whose_page_is_being_read_again_keeps_its_ask(setup: Setup):
    asked_at = datetime(2026, 11, 29, 9)
    offer_id = setup.offer(_url("1"), reread_requested_at=asked_at)
    setup.answer(77, contract="cdi")

    setup.retriage(MISSING_CONTRACT)

    offer, _ = setup.stored(offer_id)
    assert (offer.contract, offer.reread_requested_at) == ("cdi", asked_at)


NEW_CARD = "--new-card"


@pytest.mark.parametrize("state", ["triaged", "later"])
@pytest.mark.parametrize("host", ["jobs.example.org", "fr.linkedin.com"])
def test_an_offer_on_the_old_card_gets_the_new_card_from_its_stored_text(
    setup: Setup, state: str, host: str
):
    offer_id = setup.offer(_url("1", host), state, contract="CDI", page_failures=2)
    assert setup.stored(offer_id)[1].card_version == 1  # triaged before #779
    setup.pages[_url("1", host)] = 200
    setup.answer(77)

    setup.retriage(NEW_CARD)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, triage.score, triage.card_version) == (state, 77, 5)
    assert (triage.tags, triage.pros) == (TAGS, CARD["pros"])
    assert (offer.description, offer.page_failures) == (OLD_TEXT, 2)  # no text was read
    assert setup.fetched == []
    assert OLD_TEXT in setup.backend.specs[0].input


def test_an_offer_on_the_card_before_sells_gets_it_and_a_selling_job_is_set_aside(setup: Setup):
    path = setup.root / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["triage"]["no_selling"] = True
    path.write_text(yaml.safe_dump(profile, allow_unicode=True), encoding="utf-8")
    offer_id = setup.offer(_url("1"))
    engine = open_database(setup.root)
    with Session(engine) as s, s.begin():  # triaged between #779 and #858
        s.execute(update(Triage).where(Triage.offer_id == offer_id).values(card_version=2))
    engine.dispose()
    setup.answer(77, sells=True)

    setup.retriage(NEW_CARD)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, offer.screened_rule, triage.score) == ("screened_out", "selling", 77)
    assert triage.card_version == 5


def test_an_offer_on_the_card_before_trains_gets_it_and_a_trainer_job_is_set_aside(setup: Setup):
    path = setup.root / "profile.yaml"
    profile = yaml.safe_load(path.read_text(encoding="utf-8"))
    profile["triage"]["no_training"] = True
    path.write_text(yaml.safe_dump(profile, allow_unicode=True), encoding="utf-8")
    offer_id = setup.offer(_url("1"))
    engine = open_database(setup.root)
    with Session(engine) as s, s.begin():  # triaged between #858 and #866
        s.execute(update(Triage).where(Triage.offer_id == offer_id).values(card_version=3))
    engine.dispose()
    setup.answer(77, trains=True)

    setup.retriage(NEW_CARD)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, offer.screened_rule, triage.score) == ("screened_out", "training", 77)
    assert triage.card_version == 5


@pytest.mark.parametrize(
    ("state", "fields"),
    [
        pytest.param("accepted", {}, id="accepted"),
        pytest.param("declined", {}, id="declined"),
        pytest.param("screened_out", {}, id="screened out"),
        pytest.param("triaged", {"origin": "old_workflow"}, id="old workflow"),
        pytest.param("triaged", {"description": None}, id="no text"),
    ],
)
def test_an_offer_decided_set_aside_without_text_or_from_the_old_workflow_keeps_its_old_card(
    setup: Setup, state: str, fields: dict[str, object], capsys: pytest.CaptureFixture[str]
):
    offer_id = setup.offer(_url("1"), state, **fields)

    setup.retriage(NEW_CARD)

    offer, triage = setup.stored(offer_id)
    assert (offer.state, triage.score, triage.card_version) == (state, 40, 1)
    assert setup.backend.specs == []
    assert "0 triaged again, 0 skipped, 0 failed." in capsys.readouterr().out


def test_new_card_run_twice_triages_each_offer_once_and_a_failed_one_again(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    failing, next_one = setup.offer(_url("1")), setup.offer(_url("2"))
    setup.fail()
    setup.answer(77)

    setup.retriage(NEW_CARD)

    offer, triage = setup.stored(failing)
    assert (offer.state, triage.score, triage.card_version) == ("triaged", 40, 1)
    printed = capsys.readouterr().out
    assert f"offer {failing}: agent triage failed: timeout" in printed
    assert "1 triaged again, 0 skipped, 1 failed." in printed

    setup.answer(78)
    setup.retriage(NEW_CARD)  # only the failed one runs again

    assert len(setup.backend.specs) == 3
    assert [setup.stored(offer_id)[1].score for offer_id in (failing, next_one)] == [78, 77]
    assert "1 triaged again, 0 skipped, 0 failed." in capsys.readouterr().out

    setup.retriage(NEW_CARD)  # every offer is on the new card: nothing runs

    assert len(setup.backend.specs) == 3
    assert "0 triaged again, 0 skipped, 0 failed." in capsys.readouterr().out


def test_two_overlapping_new_card_runs_keep_the_first_card_written_and_triage_no_more(
    setup: Setup, capsys: pytest.CaptureFixture[str]
):
    first, second = setup.offer(_url("1")), setup.offer(_url("2"))
    setup.answer(71, 72, 73)  # the second run's two offers, then the first run's offer 1
    fake = setup.backend
    started: list[int] = []

    class SecondRunMeanwhile:
        def run(self, spec: AgentSpec) -> AgentResult:
            if not started:  # while the first run triages offer 1, a second run starts
                started.append(1)
                main(["retriage", NEW_CARD], runner=AgentRunner(fake))
            return fake.run(spec)

    main(["retriage", NEW_CARD], runner=AgentRunner(SecondRunMeanwhile()))

    assert [setup.stored(offer_id)[1].score for offer_id in (first, second)] == [71, 72]
    assert len(fake.specs) == 3  # offer 2 is not triaged again by the first run
    printed = capsys.readouterr().out
    assert "2 triaged again, 0 skipped, 0 failed." in printed  # the second run
    assert f"offer {first}: another run gave it the new card meanwhile" in printed
    assert "0 triaged again, 1 skipped, 1 failed." in printed  # the first run
