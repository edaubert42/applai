"""Offers the ATS searches stored before #818 take their company from their URL's slug: a data
migration repairs them on the real database, upgraded from the revision before it."""

import shutil
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import select
from sqlalchemy.orm import Session

from applai.database import open_database
from applai.models import Application, DraftAnswer, Offer
from applai.offers import screening

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
BEFORE = "0054"  # the revision before the repair
WORKDAY = "https://brindille.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/AI-Engineer_R1"
RECRUITEE = "https://northwind.recruitee.com/o/ai-engineer"
GREENHOUSE = "https://job-boards.greenhouse.io/northwind54/jobs/4012345007"
LEVER = "https://jobs.lever.co/northwind-labs/0b9e2c6a-1f7d-4a5e-9c3b-2d8e7f6a5b4c"
OLD_WORKDAY = "https://nw.wd3.myworkdayjobs.com/en-US/Careers/job/Paris/Data-Engineer_R2"
TALEEZ = "https://taleez.com/apply/data-engineer-paris"
LINKEDIN = "https://www.linkedin.com/jobs/view/4100000009"
# A slug with a known prefix or suffix, the company the search stored then, the repaired one.
AFFIXED = [
    ("northwindjobs", "Northwindjobs", "Northwind"),
    ("northwindcareers", "Northwindcareers", "Northwind"),
    ("northwindtechnology", "Northwindtechnology", "Northwind"),
    ("northwindlinkedin", "Northwindlinkedin", "Northwind"),
    ("northwindioinc", "Northwindioinc", "Northwind"),
    ("northwindhq", "Northwindhq", "Northwind"),
    ("teamnorthwind", "Teamnorthwind", "Northwind"),
    ("jobs", "Jobs", "Jobs"),  # only such a word: as it is
]


def _greenhouse(slug: str) -> str:
    return f"https://job-boards.greenhouse.io/{slug}/jobs/4012345099"


# The offers as stored before the repair: URL, company, source; and the company after it.
OFFERS = [
    (WORKDAY, "Myworkdayjobs.com", "search_ats", "Brindille"),
    (RECRUITEE, "Paris", "search_ats", "Northwind"),
    (GREENHOUSE, "Northwind54", "search_ats", "Northwind"),
    (_greenhouse("northwind-54"), "Northwind 54", "search_ats", "Northwind"),  # words apart
    (LEVER, "Northwind Labs", "search_ats", "Northwind Labs"),  # names its slug already
    (_greenhouse("brindillestudio"), "Brindille Studio", "search_ats", "Brindille Studio"),
    (TALEEZ, "Paris", "search_ats", "Paris"),  # no slug
    (OLD_WORKDAY, "Northwind", None, "Northwind"),  # the old workflow's, a short slug
    (_greenhouse("pivoine"), "Brindille", "alert_linkedin", "Brindille"),  # another source
    *((_greenhouse(slug), stored, "search_ats", repaired) for slug, stored, repaired in AFFIXED),
]


def _alembic(connection: object) -> Config:
    config = Config()
    config.set_main_option("script_location", "applai:migrations")
    config.attributes["connection"] = connection
    return config


def _stored_before_the_repair(data_dir: Path, *offers: Offer) -> None:
    """Store offers on a database at the revision before the repair, as they were then."""
    engine = open_database(data_dir)
    with Session(engine) as session, session.begin():
        session.add_all(offers)
    with engine.begin() as connection:
        command.downgrade(_alembic(connection), BEFORE)
    engine.dispose()


def _upgraded(data_dir: Path) -> dict[str, tuple[str, datetime]]:
    """Open the database, which upgrades it: each offer's company and update time, by URL."""
    engine = open_database(data_dir)
    with Session(engine) as session:
        rows = {o.url: (o.company, o.updated_at) for o in session.scalars(select(Offer))}
    engine.dispose()
    return rows


def _offer(url: str, company: str, source: str | None, **fields: object) -> Offer:
    return Offer(user_id=1, url=url, title="Data engineer", company=company, source=source,
                 **fields)  # fmt: skip


def test_the_repair_gives_each_offer_of_the_searches_its_slugs_company_and_no_other(
    tmp_path: Path,
):
    _stored_before_the_repair(tmp_path, *(_offer(u, c, s) for u, c, s, _ in OFFERS))

    companies = {url: company for url, (company, _) in _upgraded(tmp_path).items()}

    assert companies == {url: repaired for url, _, _, repaired in OFFERS}


def test_the_repair_is_the_migration_after_the_last_one_and_a_second_run_changes_nothing(
    tmp_path: Path,
):
    head = (Path(__file__).parents[1] / "src/applai/migrations/HEAD").read_text().strip()
    assert int(head) >= int(BEFORE) + 1
    assert list((Path(__file__).parents[1] / "src/applai/migrations/versions").glob("0055_*"))
    _stored_before_the_repair(tmp_path, *(_offer(u, c, s) for u, c, s, _ in OFFERS))
    first = _upgraded(tmp_path)
    engine = open_database(tmp_path)
    with engine.begin() as connection:
        command.downgrade(_alembic(connection), BEFORE)
    engine.dispose()

    assert _upgraded(tmp_path) == first


def test_an_applied_to_offer_is_repaired_and_what_was_sent_stays_as_it_was(tmp_path: Path):
    fields = [{"label": "Pourquoi Northwind54 ?", "value": "Northwind54 construit…"}]
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():
        for url, state in ((GREENHOUSE, "sent"), (RECRUITEE, "dropped")):
            offer = _offer(url, "Northwind54" if url == GREENHOUSE else "Paris", "search_ats",
                           state="accepted")  # fmt: skip
            session.add(offer)
            session.flush()
            application = Application(user_id=1, offer_id=offer.id, state=state,
                                      filled_fields=fields)  # fmt: skip
            session.add(application)
            session.flush()
            session.add(DraftAnswer(user_id=1, application_id=application.id, kind="cover_letter",
                                    field_index=0, label="Lettre", sentences=[],
                                    text="Northwind54 m'attire."))  # fmt: skip
    with engine.begin() as connection:
        command.downgrade(_alembic(connection), BEFORE)
    engine.dispose()

    companies = {url: company for url, (company, _) in _upgraded(tmp_path).items()}

    assert companies == {GREENHOUSE: "Northwind", RECRUITEE: "Northwind"}
    engine = open_database(tmp_path)
    with Session(engine) as session:
        applications = session.scalars(select(Application).order_by(Application.id)).all()
        assert [(a.state, a.filled_fields) for a in applications] == [
            ("sent", fields), ("dropped", fields),
        ]  # fmt: skip
        answers = session.scalars(select(DraftAnswer.text)).all()
        assert answers == ["Northwind54 m'attire."] * 2
    engine.dispose()


def test_once_repaired_an_offer_already_applied_to_from_another_site_is_screened_out(
    tmp_path: Path,
):
    candidate = tmp_path / "candidate"
    shutil.copytree(DEMO_DIR, candidate)
    passing = {"contract": "CDI", "location": "Paris - 75", "work_mode": "onsite",
               "years_required": 2}  # fmt: skip
    earlier = _offer(LINKEDIN, "Brindille", "alert_linkedin", state="accepted", **passing)
    found = _offer(WORKDAY, "Myworkdayjobs.com", "search_ats", state="triaged", **passing)
    engine = open_database(tmp_path)
    with Session(engine) as session, session.begin():
        session.add_all([earlier, found])
        session.flush()
        session.add(Application(user_id=1, offer_id=earlier.id, state="sent"))
    with engine.begin() as connection:
        command.downgrade(_alembic(connection), BEFORE)
    engine.dispose()

    engine = open_database(tmp_path)
    assert screening.rescreen_waiting(engine, candidate) == 1

    with Session(engine) as session:
        offer = session.scalars(select(Offer).where(Offer.url == WORKDAY)).one()
        assert (offer.company, offer.state) == ("Brindille", "screened_out")
        assert offer.screened_rule == screening.ALREADY_APPLIED
    engine.dispose()
