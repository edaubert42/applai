"""The watch reads the job alerts in the candidate's mailbox, against a fake Microsoft network."""

import re
import stat
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

import pytest
from fake_microsoft import (
    ACCESS_TOKEN,
    CLIENT_ID,
    NOW,
    OFFER_SITE,
    REFRESH_TOKEN,
    SIGN_IN_PAGE,
    USER_CODE,
    FakeMicrosoft,
    alert_mail,
    signed_in_mailbox,
    stored_mail_reads,
    stored_offers,
)
from fake_microsoft import microsoft as microsoft  # fixture
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from applai.cli import main
from applai.database import open_database
from applai.models import Offer
from applai.watch.alerts import read_alert
from applai.watch.mail import MailAuthError, Mailbox, read_alerts

# sender: (offers listed, the first two as (url, title, company, location, contract));
# a url of None is one the alert only gives behind a click-tracking redirect.
EXPECTED = {
    "linkedin": (6, [
        ("https://www.linkedin.com/comm/jobs/view/0000977062/", "IA Engineer", "Vistelle",
         "Courbevoie (Hybride)", None),
        ("https://www.linkedin.com/comm/jobs/view/0000450848/", "AI Engineer / FDE", "Citélien",
         "Ville de Paris (Hybride)", None),
    ]),
    "wttj": (2, [
        (None, "Software Engineer - Stagiaire/Alternant", "Grillon IA", "Paris", "Stage"),
        (None, "Data Engineer - Stage", "Mésange Robotique", "Paris", "Stage"),
    ]),
    "hellowork": (11, [  # one listed twice in the alert
        (None, "Responsible ai Engineer H/F", "Strateo France", "Paris - 75", "CDI"),
        (None, "Data & ai Product & Process Design Expert H/F", "Pointcarré", "Paris - 75", "CDI"),
    ]),
    "jobteaser": (10, [
        (None, "Sales Development Intern, Services", "Logipass", "Paris (France)", "Stage"),
        (None, "TFE/PFE - Assistant Ingénieur Travaux (H/F)", "Batiroc Travaux",
         "Multilocalisation", "Stage"),
    ]),
    "lesjeudis": (5, [
        ("https://lesjeudis.com/offers/x00x000x-00xx-0000-xxxx-00000x394707",
         "Applied AI Engineer, CyberSecurity, Defense", "Nébulix IA", "Paris", None),
        ("https://lesjeudis.com/offers/0000x00x-0x00-000x-x00x-00xxxx364517",
         "Consultant junior AI Engineer - F/H/N", "Octaval Conseil", "Paris", None),
    ]),
    "google": (3, [  # one listed in two places
        (None, "Data Engineer Junior - Plateforme Média F/H", "Héron Data", "Paris, France", None),
        (None, "Analytics Engineer", "Banque Ortolan", "Île-de-France, France", None),
    ]),
}  # fmt: skip


def test_mail_login_prints_microsofts_code_and_url_then_stores_the_token_cache_not_the_token(
    tmp_path: Path,
    microsoft: FakeMicrosoft,
    engine: Engine,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("APPLAI_MS_CLIENT_ID", CLIENT_ID)

    main(["mail", "login"], http=microsoft.client)

    printed = capsys.readouterr()
    assert USER_CODE in printed.out
    assert SIGN_IN_PAGE in printed.out
    for token in (ACCESS_TOKEN, REFRESH_TOKEN):
        assert token not in printed.out + printed.err
    cache = tmp_path / "ms_token.json"
    assert stat.S_IMODE(cache.stat().st_mode) == 0o600  # the candidate's only
    # A later run reads the mailbox with the stored cache, without signing in again.
    microsoft.mails.append(alert_mail("lesjeudis"))
    read_alerts(engine, Mailbox(tmp_path, CLIENT_ID, microsoft.client))
    assert len(stored_offers(engine)) == 5


@pytest.mark.parametrize("sender", sorted(EXPECTED))
def test_each_senders_alert_yields_its_offers(
    sender: str, tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    alert = alert_mail(sender)
    microsoft.mails.append(alert)

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    count, first_two = EXPECTED[sender]
    offers = stored_offers(engine)
    assert len(offers) == count
    for offer, (url, *given) in zip(offers, first_two, strict=False):
        assert [offer.title, offer.company, offer.location, offer.contract] == given
        if url is None:  # where the redirect leads, without its tracking query
            assert offer.url.startswith(f"https://{OFFER_SITE}/")
            assert "?" not in offer.url
        else:
            assert offer.url == url
    assert len({offer.url for offer in offers}) == count
    for offer in offers:
        assert (offer.source, offer.state) == (f"alert_{sender}", "new")
        assert (offer.board is not None) == (sender == "google")  # only Google's names one
        assert offer.received_at == alert.received.replace(tzinfo=None)


def test_a_mail_already_read_is_never_read_again(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    microsoft.mails += [alert_mail("lesjeudis"), alert_mail("wttj", NOW - timedelta(minutes=30))]
    mailbox = signed_in_mailbox(tmp_path, microsoft)
    read_alerts(engine, mailbox)
    first = [offer.url for offer in stored_offers(engine)]
    microsoft.bodies_read.clear()

    read_alerts(engine, mailbox)

    assert [offer.url for offer in stored_offers(engine)] == first
    assert len(first) == 7
    assert microsoft.bodies_read == []
    assert [mail.message_id for mail in stored_mail_reads(engine)] == [
        m.id for m in microsoft.mails
    ]


def test_an_offer_whose_url_is_known_is_not_created_again(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    known = EXPECTED["lesjeudis"][1][0][0]
    with Session(engine) as session:
        session.add(Offer(user_id=1, url=known, title="AI Engineer", company="Nébulix IA",
                          state="triaged"))  # fmt: skip
        session.commit()
    # The same offers again in the next day's alert.
    microsoft.mails += [alert_mail("lesjeudis", NOW - timedelta(days=1)), alert_mail("lesjeudis")]

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    offers = stored_offers(engine)
    assert len(offers) == 5
    assert [(o.url, o.title, o.state) for o in offers[:1]] == [(known, "AI Engineer", "triaged")]


def test_an_offer_known_from_another_site_is_not_created_again(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    linkedin = "https://www.linkedin.com/comm/jobs/view/0000123400/"
    with Session(engine) as session:
        session.add(Offer(user_id=1, url=linkedin, title="Consultant Junior AI Engineer",
                          company="OCTAVAL conseil", location="Paris (Hybride)",
                          state="triaged"))  # fmt: skip
        session.commit()
    microsoft.mails.append(alert_mail("lesjeudis"))  # as "Consultant junior AI Engineer - F/H/N"

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    offers = stored_offers(engine)
    assert [o.company for o in offers].count("Octaval Conseil") == 0
    assert (offers[0].url, offers[0].state) == (linkedin, "triaged")
    assert len(offers) == 5


def test_a_workday_offer_known_under_another_of_its_urls_is_not_created_again(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    stored = "https://exemple.wd3.myworkdayjobs.com/de-DE/Exemple_Careers/job/Data-Engineer_REQ-100"
    # The card of a LesJeudis alert is the link naming lesjeudis.com/offers/, here in the query.
    found = (
        "https://exemple.wd3.myworkdayjobs.com/en-US/exemple_careers/job/Paris/"
        "Data-Engineer_REQ-100/apply?ref=lesjeudis.com/offers/x00x000x"
    )
    with Session(engine) as session:
        session.add(Offer(user_id=1, url=stored, title="Stagiaire Data", company="Exemple",
                          state="triaged"))  # fmt: skip
        session.commit()
    mail = alert_mail("lesjeudis")
    listed = quote("https://lesjeudis.com/offers/x00x000x-00xx-0000-xxxx-00000x394707", safe="")
    assert listed in mail.html
    mail.html = mail.html.replace(listed, quote(found, safe=""))
    microsoft.mails.append(mail)

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    urls = [o.url for o in stored_offers(engine)]
    assert found not in urls and stored in urls
    assert len(urls) == 5  # the stored one and the four other offers of the alert


def test_reading_starts_after_the_last_mail_read_and_catches_up(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    last_read = NOW - timedelta(days=2)
    microsoft.mails.append(alert_mail("lesjeudis", last_read))
    mailbox = signed_in_mailbox(tmp_path, microsoft)
    read_alerts(engine, mailbox)
    # Received while applAI was closed: more than one page of Graph's results.
    for hours, sender in enumerate(["linkedin", "wttj", "jobteaser"], start=1):
        microsoft.mails.append(alert_mail(sender, last_read + timedelta(hours=hours)))

    read_alerts(engine, mailbox)

    assert microsoft.filters[-1].startswith(f"receivedDateTime ge {last_read:%Y-%m-%dT%H:%M:%SZ} ")
    sources = {offer.source for offer in stored_offers(engine)}
    assert sources == {"alert_lesjeudis", "alert_linkedin", "alert_wttj", "alert_jobteaser"}


@pytest.mark.parametrize("token", ["missing", "expired", "refused by Graph"])
def test_an_expired_or_missing_token_raises_mail_auth_error(
    token: str, tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    microsoft.mails.append(alert_mail("lesjeudis"))
    microsoft.lifetime = 60  # MSAL refreshes a token this close to its end
    mailbox = Mailbox(tmp_path, CLIENT_ID, microsoft.client)
    if token != "missing":
        mailbox.login(lambda _: None)
    microsoft.refuses_refresh = token == "expired"
    microsoft.revoked = token == "refused by Graph"

    with pytest.raises(MailAuthError):
        read_alerts(engine, mailbox)

    assert stored_offers(engine) == []


def test_an_alert_that_cannot_be_parsed_is_recorded_as_an_error_with_its_sender(
    tmp_path: Path,
    microsoft: FakeMicrosoft,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
):
    monkeypatch.setenv("APPLAI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("APPLAI_MS_CLIENT_ID", CLIENT_ID)
    signed_in_mailbox(tmp_path, microsoft)
    unknown_layout = alert_mail("linkedin", NOW - timedelta(hours=2), id="linkedin-new-layout")
    unknown_layout.html = "<p>Votre profil a été consulté 3 fois cette semaine.</p>"
    microsoft.mails += [unknown_layout, alert_mail("lesjeudis")]

    main(["mail", "read"], http=microsoft.client)

    assert "jobalerts-noreply@linkedin.com" in capsys.readouterr().out
    engine = open_database(tmp_path)
    try:
        mails = [(m.message_id, m.sender, m.error is not None) for m in stored_mail_reads(engine)]
        offers = stored_offers(engine)
    finally:
        engine.dispose()
    assert mails == [
        ("linkedin-new-layout", "jobalerts-noreply@linkedin.com", True),
        (f"lesjeudis-{NOW - timedelta(hours=1):%d%H%M}", "emploi@alertes.lesjeudis.com", False),
    ]
    assert len(offers) == 5


def test_a_tracking_link_that_leads_nowhere_is_recorded_as_an_error_and_stops_nothing(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    microsoft.redirects_loop = True
    microsoft.mails += [alert_mail("wttj", NOW - timedelta(hours=2)), alert_mail("lesjeudis")]
    mailbox = signed_in_mailbox(tmp_path, microsoft)

    reading = read_alerts(engine, mailbox)

    assert [(m.sender, m.error is not None) for m in stored_mail_reads(engine)] == [
        ("alerts@welcometothejungle.com", True),
        ("emploi@alertes.lesjeudis.com", False),
    ]
    assert [offer.source for offer in stored_offers(engine)] == ["alert_lesjeudis"] * 5
    assert len(reading.errors) == 1
    assert "alerts@welcometothejungle.com" in reading.errors[0]
    microsoft.bodies_read.clear()
    read_alerts(engine, mailbox)
    assert microsoft.bodies_read == []  # the failed alert is not read again


def test_offers_that_differ_only_by_their_query_stay_two_offers_without_the_tracking(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    microsoft.offers_by_query = True
    microsoft.mails.append(alert_mail("wttj"))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    urls = [offer.url for offer in stored_offers(engine)]
    assert len(urls) == 2
    assert all(url.startswith(f"https://{OFFER_SITE}/offer?id=") for url in urls)
    assert all("utm_source" not in url and "#" not in url for url in urls)


def test_the_same_title_and_company_in_two_places_is_one_offer_the_first_listed(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    microsoft.mails.append(alert_mail("google"))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    same = [offer for offer in stored_offers(engine) if offer.company == "Pinson Médias"]
    assert [(offer.title, offer.location) for offer in same] == [
        ("Data Engineer Streaming - Paris (H/F)", "Saint-Denis, France"),
    ]


def test_a_google_offer_behind_a_consent_page_has_googles_page_for_its_url(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    targets: list[str] = []
    microsoft.consent_targets = targets
    microsoft.mails.append(alert_mail("google"))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    urls = [offer.url for offer in stored_offers(engine)]
    assert len(targets) == 4
    assert urls == targets[:3]  # the fourth is the third's offer in another place
    assert not any("consent" in url for url in urls)


def test_an_offer_keeps_the_board_its_google_alert_names(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    microsoft.mails.append(alert_mail("google"))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    boards = [offer.board for offer in stored_offers(engine)]
    assert boards == ["WhatJobs", "Jobijoba", "Jobijoba"]


def test_a_google_alert_is_read_as_graph_returns_it_without_spaces_in_its_styles(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    alert = alert_mail("google")
    microsoft.mails.append(replace(alert, html=re.sub(r":\s+", ":", alert.html)))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    assert len(stored_offers(engine)) == EXPECTED["google"][0]


def test_a_jobteaser_offer_without_a_company_line_is_read_with_an_empty_company(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    alert = alert_mail("jobteaser")
    company = re.compile(r'<span class="t-subhead[^>]*>Logipass</span>')
    assert len(company.findall(alert.html)) == 1
    microsoft.mails.append(replace(alert, html=company.sub("", alert.html)))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    offers = stored_offers(engine)
    assert len(offers) == EXPECTED["jobteaser"][0]
    without = offers[0]
    assert (without.title, without.company, without.location, without.contract) == (
        "Sales Development Intern, Services",
        "",
        "Paris (France)",
        "Stage",
    )
    assert offers[1].company == "Batiroc Travaux"


def test_read_alert_linkedin_extracts_decoded_logo_urls_and_handles_missing_logo():
    html = alert_mail("linkedin").html
    offers = read_alert("alert_linkedin", html)
    assert len(offers) == 6
    assert all(
        o.logo is not None
        and o.logo.startswith("https://media.licdn.com/dms/image/")
        and "&amp;" not in o.logo
        and "&v=beta&t=" in o.logo
        for o in offers
    )
    assert "vistelle_team_logo" in (offers[0].logo or "")

    no_img = re.sub(r"<img[^>]*media\.licdn\.com[^>]*>", "", html, count=1)
    offers_without_first = read_alert("alert_linkedin", no_img)
    assert len(offers_without_first) == 6
    assert offers_without_first[0].logo is None
    assert offers_without_first[0].company == "Vistelle"
    assert offers_without_first[1].logo is not None


def test_read_alerts_downloads_linkedin_logos_and_reuses_cached_company_logos(
    tmp_path: Path, microsoft: FakeMicrosoft, engine: Engine
):
    logo_bytes = b"\x89PNG\r\n\x1a\nlinkedin-logo-bytes"
    microsoft.logo_response = (200, logo_bytes, "image/png")
    microsoft.unique_logos = True
    (tmp_path / "logos").mkdir()
    cached_bytes = b"\x89PNG\r\n\x1a\nalready-cached"
    (tmp_path / "logos" / "vistelle.png").write_bytes(cached_bytes)
    microsoft.mails.append(alert_mail("linkedin"))

    read_alerts(engine, signed_in_mailbox(tmp_path, microsoft))

    offers = stored_offers(engine)
    assert len(offers) == 6
    assert offers[0].logo == "vistelle.png"
    assert (tmp_path / "logos" / "vistelle.png").read_bytes() == cached_bytes
    assert not any("vistelle_team_logo" in u for u in microsoft.logo_requests)
    assert len(microsoft.logo_requests) == 5
    for offer in offers[1:]:
        assert offer.logo is not None
        assert (tmp_path / "logos" / offer.logo).read_bytes().startswith(logo_bytes)


@pytest.mark.parametrize(
    "bad_response",
    [(403, b"forbidden", "text/plain"), (200, b"<html>not an image</html>", "text/html")],
    ids=["http-403", "non-image"],
)
def test_failed_linkedin_logo_download_keeps_offer_without_error_and_retries_later(
    tmp_path: Path,
    microsoft: FakeMicrosoft,
    engine: Engine,
    bad_response: tuple[int, bytes, str],
):
    microsoft.logo_response = bad_response
    first = alert_mail("linkedin", NOW - timedelta(hours=2), id="linkedin-1")
    microsoft.mails.append(first)
    mailbox = signed_in_mailbox(tmp_path, microsoft)

    reading = read_alerts(engine, mailbox)

    assert reading.alerts == 1 and reading.offers == 6 and reading.errors == []
    assert [m.error for m in stored_mail_reads(engine)] == [None]
    assert all(o.logo is None for o in stored_offers(engine))

    # A later alert, another offer of the same company, retries downloading the logo.
    logo_bytes = b"\x89PNG\r\n\x1a\nretried-logo"
    microsoft.logo_response = (200, logo_bytes, "image/png")
    microsoft.logo_requests.clear()
    second_html = first.html.replace("0000977062", "0000999999").replace(
        "> IA Engineer <", "> Data Engineer <"
    )
    microsoft.mails.append(
        replace(first, id="linkedin-2", received=NOW - timedelta(hours=1), html=second_html)
    )

    read_alerts(engine, mailbox)

    retried = next(o for o in stored_offers(engine) if "0000999999" in o.url)
    assert retried.logo == "vistelle.png"
    assert (tmp_path / "logos" / "vistelle.png").read_bytes() == logo_bytes
    assert any("vistelle_team_logo" in u for u in microsoft.logo_requests)
