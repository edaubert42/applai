"""Filling attaches a CV built for the offer: its language, its contract, CV_First_Last.pdf."""

from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from demo_cv import ENGLISH, FRENCH, demo_cv_sources, demo_headline, pdf_text
from helpers import edit_cv_source
from pivoine_filling import (
    CV_BYTES,
    FORM,
    IDENTITY,
    filling_client,
    stored_application,
)
from pivoine_filling import data_dir as data_dir  # fixture
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.form.fill_files import LETTER_PDF, file_path
from applai.models import Application, Offer
from applai.profile import Identity, ProfileError, load_profile
from applai.texts.cv import Lang, cv_name, offer_contract, offer_language


def _offer_application(
    engine: Engine, title: str, description: str | None, contract: str | None
) -> int:
    with Session(engine) as session, session.begin():
        offer = Offer(user_id=1, url=f"https://jobs.example.org/pivoine/{uuid4()}", title=title,
                      company="Pivoine Analytics", state="accepted", description=description,
                      contract=contract)  # fmt: skip
        session.add(offer)
        session.flush()
        application = Application(user_id=1, offer_id=offer.id, state="drafted",
                                  form_url=FORM, form_fields=IDENTITY)  # fmt: skip
        session.add(application)
        session.flush()
        return application.id


def _served(
    data_dir: Path, engine: Engine, title: str, description: str | None, contract: str | None
) -> tuple[int, Any]:
    """Check the answers of a new application, which plans its fill, then fetch its CV."""
    application_id = _offer_application(engine, title, description, contract)
    with filling_client(data_dir) as client:
        checked = client.post(f"/api/applications/{application_id}/answers-checked")
        assert checked.status_code == 204
        return application_id, client.get(f"/api/applications/{application_id}/files/cv")


def test_an_english_full_time_offer_gets_the_english_permanent_cv_named_after_the_candidate(
    data_dir: Path, engine: Engine
):
    demo_cv_sources(data_dir, "fr", "en")

    _, response = _served(data_dir, engine, "Data engineer", ENGLISH, "FULL_TIME")

    assert response.status_code == 200
    assert demo_headline("en", "permanent") in pdf_text(response.content)
    assert 'filename="CV_Jeanne_Dupont.pdf"' in response.headers["content-disposition"]


def test_a_french_offer_titled_stage_gets_the_french_internship_headline(
    data_dir: Path, engine: Engine
):
    demo_cv_sources(data_dir, "fr", "en")

    _, response = _served(data_dir, engine, "Stage data engineer", FRENCH, None)

    assert response.status_code == 200
    assert demo_headline("fr", "internship") in pdf_text(response.content)


def test_an_offer_without_contract_gets_the_first_target_contract_the_source_has(
    data_dir: Path, engine: Engine
):
    demo_cv_sources(data_dir, "fr", "en")
    edit_cv_source(data_dir, lambda source: source["headlines"].pop("permanent"))

    _, response = _served(data_dir, engine, "Data engineer", FRENCH, None)

    assert response.status_code == 200
    assert demo_headline("fr", "freelance") in pdf_text(response.content)


def test_an_unknown_contract_gets_the_first_target_contract(data_dir: Path, engine: Engine):
    demo_cv_sources(data_dir, "fr", "en")

    _, response = _served(data_dir, engine, "Data engineer", FRENCH, "Whatever")

    assert demo_headline("fr", "permanent") in pdf_text(response.content)


def test_a_profile_with_only_a_french_source_gets_the_french_cv_for_an_english_offer(
    data_dir: Path, engine: Engine
):
    demo_cv_sources(data_dir, "fr")

    _, response = _served(data_dir, engine, "Data engineer", ENGLISH, "FULL_TIME")

    assert demo_headline("fr", "permanent") in pdf_text(response.content)


def test_a_source_on_two_pages_fails_the_filling_and_serves_nothing(data_dir: Path, engine: Engine):
    demo_cv_sources(data_dir, "fr", "en")
    edit_cv_source(data_dir, lambda source: source.update(projects=source["projects"] * 10))

    application_id, response = _served(data_dir, engine, "Data engineer", FRENCH, "CDI")

    application = stored_application(engine, application_id)
    assert (application.state, application.fill_plan) == ("answers_checked", None)
    assert application.fill_error == "cv_checks_failed:cv_fr.yaml: cv_pages:2"
    assert response.status_code == 404  # no fill plan: nothing to attach
    assert not (data_dir / "applications" / str(application_id) / "cv.pdf").exists()


def _served_without_file_field(data_dir: Path, engine: Engine, title: str) -> tuple[int, Any]:
    """Like _served, for a form read with no file field (its CV is asked on a later page)."""
    application_id = _offer_application(engine, title, FRENCH, "CDI")
    with Session(engine) as session, session.begin():
        application = session.get_one(Application, application_id)
        application.form_fields = [f for f in IDENTITY if f["type"] != "file"]
    with filling_client(data_dir) as client:
        checked = client.post(f"/api/applications/{application_id}/answers-checked")
        assert checked.status_code == 204
        return application_id, client.get(f"/api/applications/{application_id}/files/cv")


def test_a_form_without_file_field_still_has_the_applications_cv_to_open_and_no_attach_action(
    data_dir: Path, engine: Engine
):
    demo_cv_sources(data_dir, "fr", "en")

    application_id, response = _served_without_file_field(data_dir, engine, "Data engineer")

    assert response.status_code == 200
    assert demo_headline("fr", "permanent") in pdf_text(response.content)
    assert 'filename="CV_Jeanne_Dupont.pdf"' in response.headers["content-disposition"]
    plan = stored_application(engine, application_id).fill_plan
    assert plan and not [a for a in plan if a["kind"] == "attach"]


def test_a_cv_that_fails_on_a_form_without_file_field_is_recorded_and_serves_nothing(
    data_dir: Path, engine: Engine
):
    demo_cv_sources(data_dir, "fr", "en")
    edit_cv_source(data_dir, lambda source: source.update(projects=source["projects"] * 10))

    application_id, response = _served_without_file_field(data_dir, engine, "Data engineer")

    application = stored_application(engine, application_id)
    assert (application.state, application.fill_plan) == ("answers_checked", None)
    assert application.fill_error == "cv_checks_failed:cv_fr.yaml: cv_pages:2"
    assert response.status_code == 404
    assert not (data_dir / "applications" / str(application_id) / "cv.pdf").exists()


def test_without_cv_sources_the_fixed_cv_is_served_under_the_candidates_name(
    data_dir: Path, engine: Engine
):
    _, response = _served(data_dir, engine, "Data engineer", ENGLISH, "FULL_TIME")

    assert (response.status_code, response.content) == (200, CV_BYTES)
    assert 'filename="CV_Jeanne_Dupont.pdf"' in response.headers["content-disposition"]


def test_the_profile_refuses_a_cv_source_outside_the_data_directory(data_dir: Path):
    profile = data_dir / "profile.yaml"
    profile.write_text(f"{profile.read_text()}cv_sources:\n  fr: ../outside.yaml\n")

    with pytest.raises(ProfileError, match="cv_sources") as refused:
        load_profile(data_dir)

    assert "outside" not in str(refused.value)


@pytest.mark.parametrize(
    ("description", "sources", "expected"),
    [
        (ENGLISH, ("fr", "en"), "en"),
        (FRENCH, ("fr", "en"), "fr"),
        (None, ("fr", "en"), "fr"),
        ("pipelines", ("fr", "en"), "fr"),  # no common word: a tie
        (ENGLISH, ("fr",), "fr"),
        (None, ("en",), "en"),
    ],
)
def test_the_offer_language_is_counted_from_common_words(
    description: str | None, sources: tuple[str, ...], expected: str
):
    assert offer_language("Data engineer", description, sources) == expected  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("title", "contract", "expected"),
    [
        ("Data engineer", "CDI", "permanent"),
        ("Data engineer", "FULL_TIME", "freelance"),  # a working time names no contract
        ("Data engineer", "Part time", "freelance"),
        ("STG - AI Automation Engineer", "FULL_TIME", "internship"),
        ("STG \N{EN DASH} AI Automation Engineer", None, "internship"),
        ("Data engineer", "permanent", "permanent"),
        ("Data engineer", "INTERN", "internship"),
        ("Data engineer", "Alternance", "apprenticeship"),
        ("Alternance data engineer", None, "apprenticeship"),
        ("Intern data engineer", "Other", "internship"),
        ("Data engineer", None, "freelance"),  # unknown: the first target with a headline
        ("Data engineer", "CDD", "freelance"),  # mapped, but the source has no fixed_term
        # a board's list of contracts names none
        ("Data engineer", "Full-time job / Internship / Apprenticeship", "freelance"),
        # who holds the contract names it too, in French and in English, in any number and gender
        ("Stagiaire data et IA", None, "internship"),
        ("Data trainee", None, "internship"),
        ("Data engineer (PFE)", None, "internship"),
        ("Data Internships", None, "internship"),
        ("Alternant(e) data scientist H/F", None, "apprenticeship"),
        ("Alternante data", None, "apprenticeship"),
        ("Alternant·e data", None, "apprenticeship"),
        ("Apprenti data (F/H)", None, "apprenticeship"),
        ("Apprenti.e data", None, "apprenticeship"),
        ("Data engineer apprentice", None, "apprenticeship"),
        ("Data engineer (contrat de professionnalisation)", None, "apprenticeship"),
        ("Data engineer", "Contrat pro", "apprenticeship"),
        # a title that names one traineeship wins over the source's contract
        ("Data engineer intern", "CDI", "internship"),
        ("Stagiaire data engineer", "CDI", "internship"),
        ("Alternance - Data engineer", "INTERN", "apprenticeship"),
        ("STG - Data engineer", "CDI", "internship"),
        # but not one that names several contracts
        ("Data engineer (stage ou alternance)", "Alternance", "apprenticeship"),
        ("Data engineer (CDI ou alternance)", "CDI", "permanent"),
        ("Stagiaire / Alternant data engineer", None, "internship"),
        # near-misses: these words name no contract
        ("Data engineer, early-stage startup", "CDI", "permanent"),
        ("Data engineer, internal tools", "CDI", "permanent"),
        ("Ingénieur apprentissage automatique", "CDI", "permanent"),
        ("STAGE - Data engineer, apprentissage automatique", None, "internship"),
        ("Graduate trainee, data", "CDI", "permanent"),
        # words with another meaning do not win over the source's contract
        ("Data engineer - Series B stage", "CDI", "permanent"),
        ("Data engineer, clinical-stage biotech", "CDI", "permanent"),
        ("Data engineer, later-stage startup", "CDI", "permanent"),
        ("Data engineer, early stages", "CDI", "permanent"),
        ("Ingénieur en apprentissage fédéré", "CDI", "permanent"),
        ("Ingénieur apprentissage auto-supervisé", "CDI", "permanent"),
        ("Ingénieur apprentissage machine", "CDI", "permanent"),
        ("Ingénieur apprentissage semi-supervisé", "CDI", "permanent"),
        # and do elsewhere
        ("Data engineer stage", "CDI", "internship"),
        ("Growth - Stage", "CDI", "internship"),
        ("Growth stage 6 mois", "CDI", "internship"),
        ("Stage - Data engineer", "CDI", "internship"),
        ("STAGE : Data engineer", "CDI", "internship"),
        ("Stage data engineer", "CDI", "internship"),
        ("Data engineer (stage)", "CDI", "internship"),
        ("Data engineer [Stage 6 mois]", "CDI", "internship"),
        ("Data engineer \N{EN DASH} stage de fin d'études", "CDI", "internship"),
        ("Data engineer (F/H) en stage", "CDI", "internship"),
        ("Stage - Ingénieur en apprentissage fédéré", "CDI", "internship"),
        ("Apprentissage - Data engineer", "CDI", "apprenticeship"),
        ("Data engineer (apprentissage)", "CDI", "apprenticeship"),
        ("Data engineer en apprentissage", "CDI", "apprenticeship"),
        ("Data engineer - Apprentissage par transfert", "CDI", "permanent"),
        ("Data engineer (alternance ou stage)", "CDI", "permanent"),
        ("Data trainee", "CDI", "internship"),
        # an English title's « stage » is an internship too, and a curly apostrophe splits words
        ("STAGE 2027 - System engineering for the development of a sensor", None, "internship"),
        ("Stage Health and Safety", "CDI", "internship"),
        ("Stage\N{EN DASH}Data engineer", "CDI", "internship"),
        ("Offre d\N{RIGHT SINGLE QUOTATION MARK}alternance - Data", "CDI", "apprenticeship"),
        ("Data", "Contrat d\N{RIGHT SINGLE QUOTATION MARK}apprentissage", "apprenticeship"),
    ],
)
def test_the_offer_contract_is_mapped_to_the_profile_words(
    title: str, contract: str | None, expected: str
):
    headlines = {"permanent", "internship", "apprenticeship", "freelance"}
    targets = ("freelance", "permanent")

    assert offer_contract(title, contract, headlines, targets) == expected


@pytest.mark.parametrize(
    ("description", "expected"),
    [
        ("Vous recherchez un stage de 6 mois.", "internship"),
        ("CDI ou alternance, selon le profil.", "freelance"),  # two contracts: none named
        ("Pipelines Python.", "freelance"),
        ("Un contrat de professionnalisation de 12 mois.", "apprenticeship"),
        # a permanent job's team, not its contract
        ("Vous encadrez un alternant et des stagiaires.", "freelance"),
        ("Le machine learning, ou apprentissage automatique.", "freelance"),
        ("Une culture de l'apprentissage continu, et du partage.", "freelance"),
        ("Aidez des jeunes en apprentissage.", "freelance"),
        ("Votre courbe d'apprentissage est rapide.", "freelance"),
        ("Deux ans d'expérience, hors stages et alternance.", "freelance"),
        ("Une première expérience en stage ou en alternance.", "freelance"),
        ("Our student and intern programs, our client management.", "freelance"),
        ("These questions will be discussed on stage.", "freelance"),
        ("Mes étudiants cherchent leur stage de fin d'études.", "freelance"),
        ("This is a permanent contract, and you will own every stage of the work.", "permanent"),
        # but the job's own
        ("Un stage conventionné de 4 à 6 mois.", "internship"),
        ("Durant ce stage, vous construirez des pipelines.", "internship"),
        ("A 6-month internship in the data team.", "internship"),
        ("During this internship, you will build pipelines.", "internship"),
        ("Contrat d\N{RIGHT SINGLE QUOTATION MARK}apprentissage, à Paris.", "apprenticeship"),
        ("Contrat en alternance, à Paris.", "apprenticeship"),
        ("Une alternance de 12 mois, à Paris.", "apprenticeship"),
        ("Contrat : Apprentissage, 12 mois.", "apprenticeship"),
        ("Un contrat d'apprentissage par l'université.", "apprenticeship"),
        ("Contrat en apprentissage par alternance.", "apprenticeship"),
        ("Un apprentissage de 12 mois, à Paris.", "apprenticeship"),
        ("Apprentissage - 24 mois", "apprenticeship"),
        ("Stage de 6 mois, possibilité de CDI.", "freelance"),
        ("Stage de fin d'études de 6 mois.", "internship"),
        ("Stage de fin d\N{RIGHT SINGLE QUOTATION MARK}étude de 4 à 6 mois.", "internship"),
        ("Stage de fin d'études d'une durée de 5 à 6 mois.", "internship"),
        ("Stage de fin d'études ou de césure de 6 mois.", "internship"),
        ("Stage conventionné, d'une durée de 6 mois.", "internship"),
        ("Stage : 4-6 mois.", "internship"),
        ("Stage ingénieur de 6 mois.", "internship"),
        ("Stage PFE de 6 mois.", "internship"),
        ("Stage ingénieur de fin d'études de 6 mois.", "internship"),
        ("Hors stage, 12 mois d'expérience.", "freelance"),
        ("Après un stage réussi, 24 mois d'expérience.", "freelance"),
        ("Startup en early stage depuis 6 mois.", "freelance"),
        ("Une culture de l'apprentissage. 5 ans d'expérience en Python.", "freelance"),
        ("Hors alternance, 5 ans d'expérience en Python.", "freelance"),
        ("Après une période d'apprentissage de 3 mois, vous serez autonome.", "freelance"),
        ("Un parcours d'apprentissage de 2 ans.", "freelance"),
        ("En growth stage depuis 18 mois.", "freelance"),
        ("Après un stage, 24 mois d'expérience en Python.", "freelance"),
        # LinkedIn's label, alone on its line, and its words elsewhere
        ("Sur site\nStagiaire / Alternant\nPostuler\nCDI selon performance.", "internship"),
        ("Stagiaire / Alternant\nCette alternance peut mener à un CDI.", "apprenticeship"),
        ("Stagiaire / Alternant\nStage ou alternance.", "internship"),
        ("Stagiaire / Alternant\nUne culture de l'apprentissage.", "internship"),
        ("Stagiaire / Alternant\nOffres similaires\nData - Alternance", "internship"),
        ("Stagiaire / Alternant\nOffres similaires\nStage/Alternance 2027", "internship"),
        ("Stagiaire / Alternant\nPremière expérience en alternance appréciée.", "internship"),
        ("Stagiaire / Alternant\nExpérience en stage ou en alternance.", "internship"),
        ("Stagiaire / Alternant\nNous cherchons un Data Analyst en alternance.", "apprenticeship"),
        ("Stagiaire / Alternant\nPoste en apprentissage.", "apprenticeship"),
        ("Stagiaire / Alternant\nThèse en apprentissage automatique.", "internship"),
        ("Stagiaire / Alternant\nAlternance - 24 mois", "apprenticeship"),
        ("Stagiaire / Alternant\nPremières expériences en alternance.", "internship"),
        ("Stagiaire / Alternant\nOffres similaires\nData Analyst en alternance", "internship"),
        # LinkedIn's page goes on after the ad, with other offers' titles
        (
            "Stagiaire / Alternant\nPipelines Python.\nActiver une alerte emploi pour des postes "
            "similaires\nPlus d\N{RIGHT SINGLE QUOTATION MARK}offres d'emploi\nData en alternance",
            "internship",
        ),
        ("Pipelines Python.\nOffres similaires\nContrat d'apprentissage - Data", "freelance"),
        ("Stage de 6 mois.\nOffres similaires\nData Analyst CDI", "internship"),
        ("Pipelines Python.\nOffres similaires\nData Analyst CDI", "freelance"),
        ("Vous encadrez un stagiaire / alternant. Poste en CDI.", "permanent"),
        ("Vous encadrez un Stagiaire / Alternant. Poste en CDI.", "permanent"),
        ("Offres similaires\nStagiaire / Alternant(e) data\nLys Conseil", "freelance"),
        ("Poste en CDI.", "permanent"),
        # « stage » is no internship in an English text
        (
            "Join us at an exciting stage of growth, where your ideas and the work of the team "
            "matter.",
            "freelance",
        ),
    ],
)
def test_an_offer_whose_contract_and_title_name_none_takes_it_from_its_description(
    description: str, expected: str
):
    headlines = {"permanent", "internship", "apprenticeship", "freelance"}
    targets = ("freelance", "permanent")

    found = offer_contract("Data engineer", "FULL_TIME", headlines, targets, description)

    assert found == expected


def test_the_description_is_not_read_when_the_title_names_a_contract():
    found = offer_contract("Alternance data", None, {"apprenticeship", "internship"}, (),
                           "Un stage de 6 mois.")  # fmt: skip

    assert found == "apprenticeship"


@pytest.mark.parametrize(
    ("first", "last", "expected"),
    [
        ("Jeanne", "Dupont", "CV_Jeanne_Dupont.pdf"),
        ("Zoé", "Lefèvre", "CV_Zoe_Lefevre.pdf"),
        ("Anne Claire", "d'Arc", "CV_Anne-Claire_d-Arc.pdf"),
        ("Léa", f"O{chr(0x2019)}Brien", "CV_Lea_O-Brien.pdf"),
    ],
)
def test_the_cv_is_named_after_the_candidate_without_accents_spaces_or_apostrophes(
    first: str, last: str, expected: str
):
    identity = Identity(
        first_name=first, last_name=last, email="x@example.org", phone="0", city="Lyon"
    )

    assert cv_name(identity) == expected


@pytest.mark.parametrize(
    ("lang", "name"),
    [("fr", "Lettre_de_motivation_Jeanne_Dupont.pdf"), ("en", "Cover_letter_Jeanne_Dupont.pdf")],
)
def test_the_letter_is_served_to_the_form_filler_under_its_languages_name_and_the_cv_under_one(
    data_dir: Path, lang: Lang, name: str
):
    directory = data_dir / "applications" / "7"
    directory.mkdir(parents=True)
    (directory / LETTER_PDF).write_bytes(b"%PDF-1.7 letter")

    letter = file_path(data_dir, 7, "cover_letter", lang)
    cv = file_path(data_dir, 7, "cv", lang)

    assert letter == (directory / LETTER_PDF, name)
    assert cv == (data_dir / "cv" / "jeanne-dupont.pdf", "CV_Jeanne_Dupont.pdf")
