"""Filling: the backend plans each field and attaches the CV or a cover letter PDF; the
form_filler agent fills the form, never sent (ADR 0003, test_form_filler)."""

from datetime import datetime
from pathlib import Path

import pytest
from demo_profile import write_profile_without_cv_sources
from letters import padded
from pivoine_filling import (
    ANSWER,
    CONTRACT,
    CV_BYTES,
    IDENTITY,
    LETTER,
    QUESTION,
    REMOTE,
    answered_application,
    filling_client,
    form_field,
    stored_application,
    stored_plan,
)
from pivoine_filling import data_dir as data_dir  # fixture
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from applai.agents import AgentResult, AgentRunner, FakeBackend, Usage
from applai.form.code_fields import by_code
from applai.form.filling import plan_fill
from applai.models import DraftAnswer
from applai.profile import BaseAnswer, Profile, ProfileError, load_profile
from applai.texts.correct import check_answers, decide
from applai.texts.draft.fields import drafted_fields
from applai.texts.drafting import draft_application
from applai.texts.gate.decision import AnswerDecision, AnswerRequest

PLAN = [{"field": 0, "label": "Prénom", "kind": "fill", "value": "Jeanne"},
        {"field": 5, "label": "CV", "kind": "attach", "value": "cv"}]  # fmt: skip


def test_identity_and_checked_answers_are_planned_by_code_and_choices_left_to_the_form_filler(
    data_dir: Path, engine: Engine
):
    application_id = answered_application(engine, [*IDENTITY, QUESTION, CONTRACT, REMOTE])

    with filling_client(data_dir) as client:  # no agent result: a run would fail the plan
        planned = client.post(f"/api/applications/{application_id}/fill").status_code

    assert (planned, stored_application(engine, application_id).fill_error) == (
        202,
        None,
    )  # no agent ran
    assert stored_plan(engine, application_id) == {  # none on 7 and 8: the form_filler picks them
        0: ("fill", "Jeanne"), 1: ("fill", "Dupont"), 2: ("fill", "jeanne.dupont@example.org"),
        3: ("fill", "+33 6 00 00 00 00"), 4: ("fill", "Lyon"), 5: ("attach", "cv"),
        6: ("fill", ANSWER),
    }  # fmt: skip


def test_a_fill_retry_forgets_a_form_error_left_on_the_row_and_one_that_fails_again_says_so(
    data_dir: Path, engine: Engine
):
    application_id = answered_application(engine, IDENTITY, form_url_error="form_page_not_read")
    profile = (data_dir / "profile.yaml").read_text()
    (data_dir / "profile.yaml").write_text(f"{profile}\ncv: ../outside.pdf\n")  # refused
    url = f"/api/applications/{application_id}/fill"

    with filling_client(data_dir) as client:
        failed = client.post(url)
        [failed_row] = client.get("/api/applications").json()["in_progress"]
        (data_dir / "profile.yaml").write_text(profile)
        retried = client.post(url)
        [retried_row] = client.get("/api/applications").json()["in_progress"]

    assert (failed.status_code, retried.status_code) == (202, 202)
    # the retry that fails again shows its own failure, and the state did not move
    assert (failed_row["state"], failed_row["cause"]["code"]) == ("answers_checked", "step_failed")
    assert failed_row["fill_error"] is not None and failed_row["form_url_error"] is None
    assert (retried_row["state"], retried_row["cause"]) == ("answers_checked", None)
    assert stored_application(engine, application_id).send_authorized_at is None  # nothing was sent


INTERNSHIP = {"title": "Stage data engineer", "contract": "Stage", "source": "alert_jobteaser"}


HEARD = [form_field("How did you hear about us?", "text"),  # fields 6 and 7
         form_field("Comment avez-vous connu cette offre ?", "textarea")]  # fmt: skip


def test_a_question_on_where_the_offer_was_found_is_not_drafted_and_filled_with_its_source(
    data_dir: Path, engine: Engine
):
    application_id = answered_application(engine, [*IDENTITY, *HEARD], offer_values=INTERNSHIP)
    no_run = FakeBackend([])

    plan_fill(AgentRunner(no_run), engine, data_dir, application_id, load_profile(data_dir))

    assert drafted_fields([*IDENTITY, *HEARD]) == ([], None)
    assert drafted_fields([*IDENTITY, QUESTION, *HEARD]) == ([6], None)
    assert no_run.specs == []
    planned = stored_plan(engine, application_id)
    assert (planned[6], planned[7]) == (("fill", "JobTeaser"), ("fill", "JobTeaser"))


@pytest.mark.parametrize(
    "label",
    [
        *("Ton portfolio (facultatif)", "Portfolio", "Diplôme", "Relevé de notes", "Transcript"),
        *("Postulez facilement", "Easy apply"),  # an import, which rewrites the form from its file
    ],
)
def test_a_second_file_field_asking_for_another_document_takes_no_cover_letter(
    data_dir: Path, engine: Engine, label: str
):
    fields = [form_field("Ton CV", "file"), {**form_field(label, "file"), "required": False}]
    application_id = answered_application(engine, fields)
    no_run = FakeBackend([])

    plan_fill(AgentRunner(no_run), engine, data_dir, application_id, load_profile(data_dir))

    assert drafted_fields(fields) == ([], None)
    assert no_run.specs == []
    assert stored_plan(engine, application_id) == {0: ("attach", "cv")}


def test_a_second_file_field_whose_label_only_holds_an_imports_words_takes_the_cover_letter():
    label = "Documents pour que vous postuliez facilement : easy apply"
    fields = [form_field("Ton CV", "file"), form_field(label, "file")]

    assert drafted_fields(fields) == ([], 1)


@pytest.mark.parametrize("label", ["Lettre de motivation", "Message au recruteur"])
def test_a_drafted_letter_is_planned_for_its_textarea_with_its_blank_lines(
    data_dir: Path, engine: Engine, label: str
):
    profile = load_profile(data_dir)
    application_id = answered_application(
        engine, [form_field(label, "textarea")], state="form_captured"
    )
    paragraphs = padded([[{"text": LETTER, "facts": ["F1"]}], [{"text": ANSWER, "facts": ["F3"]}],
                         [{"text": "Je serais ravie d'en parler.", "facts": ["F1"]}]])  # fmt: skip
    talk = paragraphs[2][0]["text"]  # followed by its filler words
    judged = AgentResult(output={"verdicts": [{"supported": True, "reason": None}] * 3},
                         usage=Usage(model="claude-haiku-5-5"))  # fmt: skip
    drafted = AgentResult(output={"answers": {}, "formal": False, "cover_letter": paragraphs},
                          usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    draft_application(AgentRunner(FakeBackend([drafted, judged])), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))
        decide(session, 1, application_id, answer.id, AnswerRequest(decision=AnswerDecision.ACCEPT))
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    body = f"{LETTER}\n\n{ANSWER}\n\n{talk}"
    assert stored_plan(engine, application_id) == {
        0: ("fill", f"Madame, Monsieur,\n\n{body}\n\nCordialement,\nJeanne Dupont"),
    }


def test_a_letter_asked_as_a_textarea_and_as_a_file_is_attached_and_the_textarea_left_unfilled(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    fields = [
        form_field("Lettre de motivation", "textarea"),
        form_field("Lettre de motivation", "file"),
    ]
    application_id = answered_application(engine, fields, state="form_captured")
    paragraphs = padded([[{"text": LETTER, "facts": ["F1"]}]] * 3)
    judged = AgentResult(output={"verdicts": [{"supported": True, "reason": None}] * 3},
                         usage=Usage(model="claude-haiku-5-5"))  # fmt: skip
    drafted = AgentResult(output={"answers": {}, "formal": False, "cover_letter": paragraphs},
                          usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    draft_application(AgentRunner(FakeBackend([drafted, judged])), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))
        decide(session, 1, application_id, answer.id, AnswerRequest(decision=AnswerDecision.ACCEPT))
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert stored_plan(engine, application_id) == {1: ("attach", "cover_letter")}


def test_an_optional_field_the_facts_cannot_answer_is_left_blank_and_nothing_blocks_the_fill(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    address = {**form_field("Adresse", "textarea"), "required": False}
    application_id = answered_application(engine, [*IDENTITY, address], state="form_captured")
    drafted = AgentResult(output={"answers": {"6": {"missing": "Les faits n'ont pas d'adresse."}}},
                          usage=Usage(model="claude-opus-5-5"))  # fmt: skip
    draft_application(AgentRunner(FakeBackend([drafted])), engine, application_id, profile)
    with Session(engine) as session, session.begin():
        [answer] = session.scalars(select(DraftAnswer))
        assert answer.status == "cleared"
        check_answers(session, 1, application_id)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert 6 not in stored_plan(engine, application_id)
    assert stored_application(engine, application_id).state == "answers_checked"


def test_a_name_field_drafting_leaves_to_identity_is_filled_with_the_name(
    data_dir: Path, engine: Engine
):
    # Drafting skips any text field naming a name; Filling fills it, never leaves it blank.
    profile = load_profile(data_dir)
    alone = answered_application(engine, [form_field("Votre nom", "text")])
    with_first = answered_application(
        engine, [form_field("Prénom", "text"), form_field("Votre nom", "text")]
    )

    for application_id in (alone, with_first):
        plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert stored_plan(engine, alone) == {0: ("fill", "Jeanne Dupont")}
    assert stored_plan(engine, with_first) == {0: ("fill", "Jeanne"), 1: ("fill", "Dupont")}


def _by_code(data_dir: Path, *labels: str) -> dict[int, str | list[str]]:
    fields = [form_field(label, "text") for label in labels]
    actions = by_code(fields, {}, load_profile(data_dir), cv=False)
    return {action.field: action.value for action in actions}


def test_a_field_asking_both_names_gets_the_full_name(data_dir: Path):
    # "Nom et prénom" holds "prénom", yet is no first-name field.
    labels = ("Nom et prénom", "Prénom et nom", "Nom complet")

    for label in labels:
        assert _by_code(data_dir, label) == {0: "Jeanne Dupont"}
    assert _by_code(data_dir, *labels) == dict.fromkeys(range(3), "Jeanne Dupont")


def test_a_full_name_label_that_goes_on_still_gets_the_full_name(data_dir: Path):
    # A hint in brackets or an asterisk after the label does not make it a first-name field.
    labels = ("Full Name (first name - last name)", "Full name *", "Nom complet (prénom et nom)")

    for label in labels:
        assert _by_code(data_dir, label) == {0: "Jeanne Dupont"}
    assert _by_code(data_dir, *labels, "Nom") == {
        0: "Jeanne Dupont", 1: "Jeanne Dupont", 2: "Jeanne Dupont", 3: "Jeanne Dupont",
    }  # fmt: skip


def test_first_and_last_name_fields_and_a_school_name_are_unchanged(data_dir: Path):
    assert _by_code(data_dir, "First name") == {0: "Jeanne"}
    assert _by_code(data_dir, "Last name") == {0: "Dupont"}
    assert _by_code(data_dir, "Nom de l'école") == {}


def test_a_first_name_field_still_gets_the_first_name_and_a_name_beside_it_the_last(
    data_dir: Path,
):
    assert _by_code(data_dir, "Prénom") == {0: "Jeanne"}
    assert _by_code(data_dir, "Prénom", "Nom") == {0: "Jeanne", 1: "Dupont"}


LINKEDIN = "https://www.linkedin.com/in/jeanne-dupont-example"
GITHUB = "https://github.com/jeanne-dupont-example"
WEBSITE = "https://jeanne-dupont.example.org"


def _with_links(data_dir: Path, **links: str) -> Profile:
    profile = load_profile(data_dir)
    answers = {**profile.base_answers, **{k: BaseAnswer(fr=v, en=v) for k, v in links.items()}}
    return profile.model_copy(update={"base_answers": answers})


def _link_plan(profile: Profile, *labels: str) -> dict[int, str | list[str]]:
    fields = [form_field(label, "text") for label in labels]
    return {a.field: a.value for a in by_code(fields, {}, profile, cv=False)}


def test_a_linkedin_or_github_field_is_filled_with_the_link_of_the_base_answers(data_dir: Path):
    profile = _with_links(data_dir, linkedin=LINKEDIN, github=GITHUB)
    linkedin = ("LinkedIn", "LinkedIn - Link", "Profil LinkedIn")
    github = ("GitHub", "Github - Link")

    plan = _link_plan(profile, *linkedin, *github)

    assert plan == {**dict.fromkeys(range(3), LINKEDIN), **dict.fromkeys(range(3, 5), GITHUB)}


def test_a_link_field_with_no_base_answer_is_left_empty(data_dir: Path):
    github_only = _with_links(data_dir, github=GITHUB)

    assert _link_plan(load_profile(data_dir), "LinkedIn - Link", "GitHub") == {}
    assert _link_plan(github_only, "LinkedIn - Link", "GitHub") == {1: GITHUB}


def test_a_site_field_gets_the_github_link_without_a_website_and_a_company_one_gets_none(
    data_dir: Path,
):
    profile = _with_links(data_dir, linkedin=LINKEDIN, github=GITHUB)

    assert _link_plan(profile, "Site Web", "Your website", "Portfolio") == dict.fromkeys(
        range(3), GITHUB
    )
    assert (
        _link_plan(profile, "Site", "Behance - Link", "Site web de l'entreprise", "Company website")
        == {}
    )


SITES = ("Site web", "Your website", "URL du site", "Site web personnel", "Other website")
PORTFOLIOS = ("Portfolio", "Portfolio URL", "Personal website or portfolio link")


def test_github_goes_in_the_site_or_portfolio_field_when_the_form_asks_it_nowhere_else(
    data_dir: Path,
):
    profile = _with_links(data_dir, linkedin=LINKEDIN, github=GITHUB, website=WEBSITE)

    for label in SITES + PORTFOLIOS:
        assert _link_plan(profile, label, "LinkedIn URL") == {0: GITHUB, 1: LINKEDIN}
    assert _link_plan(profile, "Site web", "Portfolio") == {0: WEBSITE, 1: GITHUB}
    assert _link_plan(profile, "Site web", "Other website") == {0: GITHUB, 1: WEBSITE}


def test_the_website_goes_in_the_site_and_portfolio_fields_when_github_has_its_own(data_dir: Path):
    profile = _with_links(data_dir, linkedin=LINKEDIN, github=GITHUB, website=WEBSITE)

    plan = _link_plan(profile, *SITES, *PORTFOLIOS, "GitHub URL", "LinkedIn URL")

    assert plan == {**dict.fromkeys(range(8), WEBSITE), 8: GITHUB, 9: LINKEDIN}


def test_drafting_leaves_every_link_field_to_the_links_of_the_profile(data_dir: Path):
    profile = _with_links(data_dir, linkedin=LINKEDIN, github=GITHUB, website=WEBSITE)

    for label in (*SITES, *PORTFOLIOS, "Site internet", "Site personnel", "Votre site"):
        fields = [form_field(label, "text"), form_field("Why us?", "textarea")]
        assert drafted_fields(fields) == ([1], None), label
        assert _link_plan(profile, label) == {0: GITHUB}, label
    company = [form_field("Site de l'entreprise", "text"), form_field("Site", "text")]
    assert drafted_fields(company) == ([0, 1], None)


# A label for each alternative of Filling's identity, name and link patterns, by what it gets.
PROFILE_LABELS = {
    "Jeanne": ("Prénom", "First name", "Given name"),
    "Dupont": ("Nom de famille", "Last name", "Family name", "Surname"),
    "Jeanne Dupont": (
        "Nom complet",
        "Votre nom complet",
        "Your full name",
        "Nom et prénom",
        "Prénom et nom",
        "Nom",
        "Votre nom",
        "Name",
        "Your name",
    ),
    "jeanne.dupont@example.org": ("E-mail", "Email", "Courriel"),
    "+33 6 00 00 00 00": (
        "Téléphone",
        "Phone",
        "Tél.",
        "Numéro de mobile",
        "Numéro de portable",
        "Contact number (mobile)",
        "Contact number - portable",
        "Mobile",
        "Portable",
    ),
    "Lyon": ("Ville", "City"),
    "1 rue de l'Exemple": (
        "Adresse",
        "Votre adresse postale",
        "Address",
        "Address line 1",
        "Street",
        "Street address",
        "Street name",
        "Street name and type",
    ),
    "69000": ("Code postal", "Postal code", "Zip code", "Zip", "Postcode"),
    "France": ("Pays", "Your country", "Pays de résidence", "Country of residence"),
    LINKEDIN: ("LinkedIn",),
    GITHUB: (
        "GitHub",
        "Votre portfolio",
        "Your portfolio URL",
        "Personal portfolio link",
        "Website or portfolio",
        "Website",
        "Personal website",
        "Site web",
        "Site internet",
        "Site personnel",
        "URL du site",
        "Votre site",
        "Other website",
        "Autre site web",
    ),
}


def test_drafting_leaves_every_identity_and_link_label_to_filling():
    for label in (label for labels in PROFILE_LABELS.values() for label in labels):
        fields = [form_field(label, "text"), form_field("Why us?", "textarea")]
        assert drafted_fields(fields) == ([1], None), label


def test_filling_fills_every_identity_and_link_label_from_the_profile(data_dir: Path):
    links = _with_links(data_dir, linkedin=LINKEDIN, github=GITHUB, website=WEBSITE)
    profile = links.model_copy(update={"identity": _with_address(data_dir).identity})

    for value, labels in PROFILE_LABELS.items():
        for label in labels:
            assert _link_plan(profile, label) == {0: value}, label


def test_a_companys_site_and_a_schools_name_are_not_filled_from_the_profile(data_dir: Path):
    profile = _with_links(data_dir, linkedin=LINKEDIN, github=GITHUB, website=WEBSITE)

    assert _link_plan(profile, "Site de l'entreprise", "Nom de l'école") == {}


def test_a_github_field_left_blank_by_the_candidate_does_not_hold_the_link(data_dir: Path):
    profile = _with_links(data_dir, github=GITHUB, website=WEBSITE)
    fields = [form_field("GitHub", "text"), form_field("Site web", "text")]

    actions = by_code(fields, {}, profile, cv=False, cleared=frozenset({0}))

    assert [(a.field, a.value) for a in actions] == [(1, GITHUB)]


def test_a_site_web_field_with_no_github_in_the_profile_is_left_empty(data_dir: Path):
    linkedin_only = _with_links(data_dir, linkedin=LINKEDIN)

    assert _link_plan(linkedin_only, "Site Web") == {}
    assert _link_plan(load_profile(data_dir), "Site Web") == {}


def _with_address(data_dir: Path) -> Profile:
    profile = load_profile(data_dir)
    identity = profile.identity.model_copy(
        update={"street": "1 rue de l'Exemple", "postal_code": "69000", "country": "France"}
    )
    return profile.model_copy(update={"identity": identity})


ADDRESS_LABELS = ("Adresse", "Code postal", "Ville", "Pays")


def test_a_form_asking_for_an_address_is_filled_with_the_profiles_address(data_dir: Path):
    profile = _with_address(data_dir)

    plan = _link_plan(profile, *ADDRESS_LABELS, "Street address", "Postal code", "Country")

    assert plan == {
        0: "1 rue de l'Exemple", 1: "69000", 2: "Lyon", 3: "France",
        4: "1 rue de l'Exemple", 5: "69000", 6: "France",
    }  # fmt: skip


def test_an_address_field_drafting_leaves_to_identity_is_not_drafted_and_is_filled(
    data_dir: Path, engine: Engine
):
    fields = [form_field(label, "text") for label in ADDRESS_LABELS]
    application_id = answered_application(engine, fields)

    plan_fill(
        AgentRunner(FakeBackend([])), engine, data_dir, application_id, _with_address(data_dir)
    )

    assert stored_plan(engine, application_id) == {
        0: ("fill", "1 rue de l'Exemple"), 1: ("fill", "69000"),
        2: ("fill", "Lyon"), 3: ("fill", "France"),
    }  # fmt: skip


def test_a_form_asking_for_an_address_when_the_profile_has_none_gets_no_action_on_it(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    assert profile.identity.street is None
    application_id = answered_application(
        engine, [form_field(label, "text") for label in ADDRESS_LABELS]
    )

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert stored_plan(engine, application_id) == {2: ("fill", "Lyon")}  # the city, as before


def test_an_address_label_that_is_not_the_candidates_own_is_left_empty(data_dir: Path):
    profile = _with_address(data_dir)

    plan = _link_plan(
        profile, "Adresse e-mail du manager", "Adresse de l'entreprise", "Pays de naissance"
    )

    assert plan == {0: profile.identity.email}  # the e-mail, as before


def test_a_label_that_is_not_the_candidates_own_name_or_phone_is_left_empty(
    data_dir: Path, engine: Engine
):
    profile = load_profile(data_dir)
    fields = [form_field("Nom de l'école", "text"), form_field("Company name", "text"),
              form_field("Êtes-vous mobile ?", "text"), form_field("Nom complet *", "text"),
              form_field("Numéro de mobile", "text")]  # fmt: skip
    application_id = answered_application(engine, fields)

    plan_fill(AgentRunner(FakeBackend([])), engine, data_dir, application_id, profile)

    assert stored_plan(engine, application_id) == {
        3: ("fill", "Jeanne Dupont"),
        4: ("fill", profile.identity.phone),
    }


def test_a_month_field_is_left_empty_for_the_candidate(data_dir: Path, engine: Engine):
    profile = load_profile(data_dir)
    application_id = answered_application(
        engine, [form_field("Prénom", "text"), form_field("De", "month")]
    )
    no_run = FakeBackend([])

    plan_fill(AgentRunner(no_run), engine, data_dir, application_id, profile)

    assert stored_plan(engine, application_id) == {0: ("fill", "Jeanne")}
    assert no_run.specs == []


@pytest.mark.parametrize("cv", ["../outside.pdf", "/etc/hostname", "link/outside.pdf"])
def test_the_profile_refuses_a_cv_outside_the_data_directory(tmp_path: Path, cv: str):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (tmp_path / "outside.pdf").write_bytes(CV_BYTES)
    (data_dir / "link").symlink_to(tmp_path)
    write_profile_without_cv_sources(data_dir)
    with (data_dir / "profile.yaml").open("a") as profile:
        profile.write(f"\ncv: {cv}\n")

    with pytest.raises(ProfileError, match="cv") as refused:
        load_profile(data_dir)

    assert cv not in str(refused.value)


@pytest.mark.parametrize(
    ("copilot_at", "kept"),
    [
        (datetime(2026, 11, 20, 12, 0), "fill_lock_failed"),  # its tab is to fill
        (None, None),  # the tab of a read or fill before: the form_filler opens its own
    ],
    ids=["copilot", "agent"],
)
def test_planning_keeps_the_lock_failure_of_the_copilot_tab_alone(
    data_dir: Path, engine: Engine, copilot_at: datetime | None, kept: str | None
):
    application_id = answered_application(
        engine, IDENTITY, fill_error="fill_lock_failed", copilot_at=copilot_at
    )

    plan_fill(
        AgentRunner(FakeBackend([])), engine, data_dir, application_id, load_profile(data_dir)
    )

    application = stored_application(engine, application_id)
    assert (application.fill_error, application.state) == (kept, "answers_checked")
    assert application.fill_plan is not None
