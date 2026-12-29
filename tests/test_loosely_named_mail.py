"""A mail that calls the company by another name than the offer still reaches its application, by
the application's title or the first word of its company, and never refuses it by itself (#1414),
against a fake Graph and model, on a real database."""

import json
from pathlib import Path

import pytest
from fake_microsoft import FakeMicrosoft, Mail
from fake_microsoft import microsoft as microsoft  # fixture
from fastapi.testclient import TestClient
from reply_mails import (
    ACKNOWLEDGMENT,
    FOLDER_ID,
    QUOTE,
    RECEIVED,
    STORED,
    acknowledgment_answer,
    agent_answer,
    application_of,
    board_row,
    mail_kinds_read,
    mark_sent,
    read_the_replies,
    reply_mail,
    sent_application,
    validated_application,
    with_updates_folder,
)
from sqlalchemy import Engine

from applai.agents import AgentError, FailureKind, FakeBackend

TITLE = "Stage - Développement d'agents IA"
RECEIPT = "Bonjour Jeanne, nous avons bien reçu votre candidature et l'étudions avec attention."
paths = pytest.mark.parametrize("path", ["new", "read again"])
STRAIGHT = "L'Atelier Brumaire"
CURLY = "L\N{RIGHT SINGLE QUOTATION MARK}Atelier Brumaire"


def _sent(
    engine: Engine, tmp_path: Path, microsoft: FakeMicrosoft, path: str, company: str, title: str
) -> int:
    """The application, marked sent before the watch reads the mail, or after it did (#896)."""
    if path == "read again":
        assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([])) == []
    app_id = validated_application(engine, company, title)
    mark_sent(engine, app_id)
    return app_id


@paths
@pytest.mark.parametrize(
    ("company", "title", "sender", "subject", "text"),
    [
        ("Groupe Bruyère", TITLE, "rh@example.org", f"Votre candidature : {TITLE}", RECEIPT),
        ("GBR", TITLE, "rh@example.org", "Suivi", f"{RECEIPT} Poste : {TITLE.upper()} (H/F)."),
        (
            "GBR",
            "Stage Agents IA - 6 mois",
            "rh@example.org",
            "Suivi",
            f"{RECEIPT} Poste : Stage Agents IA F/H - 6 mois.",
        ),
        ("Brindille Conseil", "AI Engineer", "brindille@example.org", "Suivi", RECEIPT),
        ("Brindille.ai", "AI Engineer", "rh@example.org", "Ta candidature chez Brindille", RECEIPT),
        ("Groupe Bruyère", "AI Engineer", "rh@example.org", "Bruyère : votre dossier", RECEIPT),
        ("Cabinet Bruyère", "AI Engineer", "bruyere@example.org", "Suivi", RECEIPT),
        ("GBR", "Développeur·se IA Python", "rh@example.org", "Développeur IA Python", RECEIPT),
        ("GBR", "Développeur IA Python", "rh@example.org", "Développeur·se IA Python", RECEIPT),
        (CURLY, "AI Engineer", "rh@example.org", STRAIGHT, RECEIPT),
        (STRAIGHT, "AI Engineer", "rh@example.org", CURLY, RECEIPT),
        (CURLY, "AI Engineer", "latelier-brumaire@example.org", "Suivi", RECEIPT),
        (CURLY, "AI Engineer", "rh@example.org", f"{CURLY.split()[0]} : suivi", RECEIPT),
    ],
    ids=[
        "title in the subject",
        "title in the text",
        "title around a gender marker",
        "company in the sender",
        "company in the subject",
        "company after « Groupe »",
        "company after « Cabinet »",
        "middle dot in the title",
        "middle dot in the mail",
        "straight apostrophe in the mail",
        "curly apostrophe in the mail",
        "elided article glued in the domain",
        "elided start of the company",
    ],
)
def test_a_mail_naming_the_title_or_the_start_of_the_company_is_read_recorded_and_filed(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    path: str,
    company: str,
    title: str,
    sender: str,
    subject: str,
    text: str,
):
    with_updates_folder(tmp_path, microsoft)
    microsoft.mails.append(Mail("reply-1", sender, RECEIVED, text, subject))
    app_id = _sent(engine, tmp_path, microsoft, path, company, title)
    backend = FakeBackend([acknowledgment_answer([app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    assert len(backend.specs) == 1
    assert application_of(engine, app_id).acknowledged_at == STORED
    assert microsoft.moves == [("reply-1", FOLDER_ID)]


@paths
@pytest.mark.parametrize(
    ("company", "title", "subject", "text"),
    [
        ("GBR", "Data Engineer", "Data Engineer", "Dix offres de Data Engineer cette semaine."),
        ("La Bruyère", "Data Engineer", "La sélection du jour", "Les soldes commencent."),
        ("Air Pivoine", "Data Engineer", "Air pur garanti", "Les soldes commencent."),
        ("Brindille Conseil", "Data Engineer", "Au jardin", "Ramassez chaque brindille."),
        ("GBR", TITLE, "Newsletter", "Le développement d'agents IA, un stage à la fois."),
        ("Groupe Bruyère", "Data Engineer", "Offre de groupe", "Les soldes commencent."),
        ("Groupe La Bruyère", "Data Engineer", "La sélection du groupe", "Les soldes commencent."),
        ("Dune", "Data Engineer", "La sélection du jour", "La visite d'une exposition."),
    ],
    ids=[
        "two-word title",
        "short first word",
        "three-letter first word",
        "first word in the text only",
        "title in another order",
        "generic first word",
        "short word after a generic one",
        "an elided article of the mail",
    ],
)
def test_a_near_miss_reaches_no_agent(
    tmp_path: Path,
    engine: Engine,
    microsoft: FakeMicrosoft,
    path: str,
    company: str,
    title: str,
    subject: str,
    text: str,
):
    microsoft.mails.append(reply_mail(text, subject=subject))
    app_id = _sent(engine, tmp_path, microsoft, path, company, title)

    assert read_the_replies(engine, tmp_path, microsoft, FakeBackend([])) == []

    assert application_of(engine, app_id).acknowledged_at is None
    assert mail_kinds_read(engine) == [("reply-1", "reply")]


def test_a_mail_naming_a_company_in_full_gives_the_agent_only_its_applications(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    named = sent_application(engine, "Pivoine", TITLE)
    sent_application(engine, "Groupe Bruyère", TITLE)
    sent_application(engine, "Brindille Conseil", "AI Engineer")
    mail = reply_mail(f"Pivoine a bien reçu votre candidature : {TITLE}.", subject="Brindille")
    microsoft.mails.append(mail)
    backend = FakeBackend([acknowledgment_answer([named])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    given = json.loads(backend.specs[0].input)["applications"]
    assert [a["id"] for a in given] == [named]


@paths
def test_a_refusal_of_an_application_named_loosely_waits_for_the_candidate_and_stays_in_the_inbox(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, client: TestClient, path: str
):
    with_updates_folder(tmp_path, microsoft)
    microsoft.mails.append(reply_mail(f"Poste : {TITLE}. Au regret, {QUOTE}."))
    app_id = _sent(engine, tmp_path, microsoft, path, "GBR", TITLE)
    backend = FakeBackend([agent_answer("refusal", [app_id], sure=True)])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []  # not read a second time

    group, row = board_row(client, app_id)
    assert (group, row["refusal_quote"]) == ("sent", QUOTE)  # « Refus probable », to confirm
    assert microsoft.moves == []
    assert client.post(f"/api/applications/{app_id}/refusal").is_success
    assert application_of(engine, app_id).state == "refused"


def test_a_failed_run_on_a_mail_naming_an_application_loosely_leaves_it_for_the_next_run(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "GBR", TITLE)
    microsoft.mails.append(reply_mail(f"{RECEIPT} Poste : {TITLE}."))
    failed = AgentError("mail_reply", FailureKind.API_ERROR)
    backend = FakeBackend([failed, acknowledgment_answer([app_id])])

    errors = read_the_replies(engine, tmp_path, microsoft, backend)

    assert len(errors) == 1 and "mail_reply" in errors[0]
    assert mail_kinds_read(engine) == [] and application_of(engine, app_id).acknowledged_at is None
    assert read_the_replies(engine, tmp_path, microsoft, backend) == []
    assert application_of(engine, app_id).acknowledged_at == STORED


def test_the_agent_is_told_what_is_no_acknowledgment_and_what_another_companys_mail_is(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    app_id = sent_application(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(reply_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([acknowledgment_answer([app_id])])

    assert read_the_replies(engine, tmp_path, microsoft, backend) == []

    prompt = " ".join(backend.specs[0].system_prompt.split())
    assert "asks the candidate to do something more" in prompt
    assert "nothing to do with those given" in prompt
