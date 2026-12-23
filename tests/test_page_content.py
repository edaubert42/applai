import json
from typing import Any

import pytest

from applai.watch.page.content import page_images, read_page

POSTING: dict[str, Any] = {
    "@context": "https://schema.org",
    "@type": "JobPosting",
    "title": "Data engineer",
    "description": "<p>Pivoine Analytics aide les bibliothèques.</p><ul><li>Python</li></ul>",
    "hiringOrganization": {"@type": "Organization", "name": "Pivoine Analytics", "logo": "/logo"},
    "jobLocation": {"address": {"addressLocality": "Paris", "postalCode": "75011"}},
    "employmentType": "CDI",
    "baseSalary": {"currency": "EUR", "value": {"minValue": 48000, "maxValue": 55000}},
}
POSTING_PAGE = (
    f'<html><head><script type="application/ld+json">{json.dumps(POSTING)}</script></head>'
    "<body><p>Autre texte</p></body></html>"
)
MISSIONS = "Vous construirez les pipelines de Pivoine Analytics."


def test_a_posting_with_a_street_address_gives_the_offer_its_address():
    address = {
        "streetAddress": "10 rue de l'Exemple",
        "postalCode": "75000",
        "addressLocality": "Paris",
    }
    posting = {**POSTING, "jobLocation": {"address": address}}
    page = f'<script type="application/ld+json">{json.dumps(posting)}</script>'

    with_street, without = read_page(page), read_page(POSTING_PAGE)

    assert with_street.address == "10 rue de l'Exemple, 75000 Paris"
    assert with_street.location == "Paris 75000"
    assert without.address is None  # no street: no address


def test_a_page_without_a_posting_gives_its_main_text():
    html = (
        "<html><head><title>Offre</title><style>p {color: red}</style></head><body>"
        "<nav>Accueil Offres</nav><main><h1>Data engineer</h1><p>Rejoignez Pivoine.</p>"
        "<script>track()</script></main><footer>Mentions légales</footer></body></html>"
    )

    assert read_page(html).description == "Data engineer\nRejoignez Pivoine."


def _posting_page(**fields: Any) -> str:
    """A HelloWork-like page: POSTING without its baseSalary's amount, with fields added."""
    posting = POSTING | {"baseSalary": {"@type": "MonetaryAmount", "currency": "EUR"}} | fields
    return f'<script type="application/ld+json">{json.dumps(posting)}</script>'


@pytest.mark.parametrize(("months", "years"), [(36, 3), (18, 1)])
def test_a_posting_gives_the_years_required_and_its_estimated_salary(months: int, years: int):
    details = read_page(
        _posting_page(
            experienceRequirements={
                "@type": "OccupationalExperienceRequirements",
                "monthsOfExperience": months,
            },
            estimatedSalary={
                "@type": "MonetaryAmount",
                "currency": "EUR",
                "value": {"minValue": 42000, "maxValue": 46000, "unitText": "YEAR"},
            },
        )
    )

    assert (details.years_required, details.salary) == (years, "42000-46000 EUR per year")
    assert details.work_mode is None  # schema.org says only whether it is remote


def test_a_telecommute_posting_gives_remote():
    details = read_page(_posting_page(jobLocationType="TELECOMMUTE"))

    assert (details.work_mode, details.years_required, details.salary) == ("remote", None, None)


def _page_with_posting(main: str) -> str:
    """A page whose JSON-LD description holds only the missions, and whose body shows main."""
    posting = POSTING | {"description": f"<p>{MISSIONS}</p>"}
    return (
        f'<html><head><script type="application/ld+json">{json.dumps(posting)}</script></head>'
        f"<body><main>{main}</main></body></html>"
    )


def test_the_page_text_holding_the_posting_description_and_more_is_the_description():
    main = (
        f"<h1>Data engineer</h1><p>{MISSIONS}</p><h2>Profil recherché</h2>"
        "<p>5 ans en Python</p><ul><li>Hybride</li><li>CDI</li></ul>"
    )

    description = read_page(_page_with_posting(main)).description

    assert MISSIONS in description
    assert all(text in description for text in ("Profil recherché", "5 ans", "Hybride"))


def test_the_posting_still_gives_the_location_and_contract_when_the_page_text_is_used():
    main = f"<p>{MISSIONS}</p><h2>Profil recherché</h2><p>Contrat : stage</p><p>Lieu : Lyon</p>"

    details = read_page(_page_with_posting(main))

    assert "Profil recherché" in details.description
    assert (details.location, details.contract) == ("Paris 75011", "CDI")


def test_a_page_text_without_the_posting_description_keeps_the_posting_description():
    main = "<p>Chargement de l'offre…</p>"  # a page drawn by script

    assert read_page(_page_with_posting(main)).description == MISSIONS


_HEAD = "<html><head><title>Data engineer H/F - Pivoine Analytics</title>{}</head>"
OG_TITLE = '<meta property="og:title" content="Data engineer (CDI)">'


@pytest.mark.parametrize(
    ("html", "title"),
    [
        (_HEAD.format(OG_TITLE) + POSTING_PAGE, "Data engineer"),  # the posting's first
        (_HEAD.format(OG_TITLE) + "<body><p>Missions</p></body></html>", "Data engineer (CDI)"),
        (
            _HEAD.format("") + "<body><p>Missions</p></body></html>",
            "Data engineer H/F - Pivoine Analytics",
        ),
        ("<body><p>Missions</p></body>", None),
    ],
)
def test_a_page_gives_its_title_from_the_posting_else_og_title_else_its_title_tag(
    html: str, title: str | None
):
    details = read_page(html)

    assert details.title == title
    assert "H/F" not in details.description  # the title tag is not the offer's text


_ORGANIZATION = (
    '<div itemprop="hiringOrganization" itemscope itemtype="http://schema.org/Organization">'
    "{}</div>"
)
# Names that are not the hiring organization's: the job's, a breadcrumb's, another organization's.
_OTHER_NAMES = (
    '<h1 itemprop="name">Data engineer</h1>'
    '<ol itemscope><li itemprop="itemListElement" itemscope><span itemprop="name">Emplois</span>'
    "</li></ol>"
    '<div itemprop="publisher" itemscope><span itemprop="name">Pivoine</span><br></div>'
)
_NESTED_NAME = '<div itemprop="address" itemscope><span itemprop="name">Siège</span></div>'


@pytest.mark.parametrize(
    "name",
    [
        '<meta itemprop="name" content="Northwind">',
        '<meta itemprop="name" content="Northwind" />',
        '<span itemprop="name">\n  <b>Northwind</b><style>b {color: red}</style>\n</span>',
        '<span itemprop="name"><svg><title>Logo</title></svg>Northwind'
        "<template>Modèle</template><noscript>Sans script</noscript></span>",
        f'<img src="/logo.png">{_NESTED_NAME}<h2 itemprop="name">Northwind</h2>',
    ],
)
def test_a_page_without_a_posting_gives_the_company_of_its_hiring_organization_microdata(name: str):
    page = f"{_OTHER_NAMES}{_ORGANIZATION.format(name)}{_OTHER_NAMES}<p>Missions</p>"

    assert read_page(page).company == "Northwind"


def test_a_posting_company_is_kept_over_the_microdata():
    organization = _ORGANIZATION.format('<span itemprop="name">Northwind</span>')

    assert read_page(POSTING_PAGE + organization).company == "Pivoine Analytics"


def test_a_posting_without_a_company_takes_the_microdata_one():
    posting = {key: value for key, value in POSTING.items() if key != "hiringOrganization"}
    page = f'<script type="application/ld+json">{json.dumps(posting)}</script>'
    organization = _ORGANIZATION.format('<span itemprop="name">Northwind</span>')

    assert read_page(page + organization).company == "Northwind"


@pytest.mark.parametrize(
    "organization",
    [
        "",
        _ORGANIZATION.format(""),
        _ORGANIZATION.format(_NESTED_NAME),
        _ORGANIZATION.format('<span itemprop="name"> </span>'),
    ],
)
def test_a_name_that_is_not_the_hiring_organizations_is_never_the_company(organization: str):
    page = f"{_OTHER_NAMES}{organization}{_OTHER_NAMES}"

    assert read_page(page).company is None


@pytest.mark.parametrize("first", ["", '<span itemprop="name">Northwind</span>'])
def test_a_page_with_several_hiring_organizations_names_no_company(first: str):
    later = _ORGANIZATION.format('<span itemprop="name">Pivoine</span>')

    assert read_page(f"<title>Emplois</title>{_ORGANIZATION.format(first)}{later}").company is None


def test_a_page_gives_its_icon_links_then_its_og_images_as_written():
    html = (
        '<head><meta property="og:image" content="/og.png">'
        '<link rel="shortcut icon" href="/icon.png"><link rel="apple-touch-icon" href="a.png">'
        '<meta name="og:image" content="https://cdn.example.org/b.png"></head>'
        "<body><p>Missions</p></body>"
    )

    assert page_images(html) == (["/icon.png"], ["/og.png", "https://cdn.example.org/b.png"])
