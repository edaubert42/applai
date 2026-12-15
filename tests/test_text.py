import pytest

from applai.text import names_company, slugify

CONFIRMATION = "Confirmation de votre candidature Brightlake"


@pytest.mark.parametrize(
    "company",
    ["Brightlake France", "Brightlake en France", "Brightlake in Canada", "Brightlake Royaume-Uni",
     "Brightlake États-Unis", "Brightlake France SAS", "Brightlake SAS"],
)  # fmt: skip
def test_a_trailing_country_is_dropped_from_the_company_as_a_legal_form_is(company: str) -> None:
    assert names_company(CONFIRMATION, company)


@pytest.mark.parametrize(
    ("text", "company", "named"),
    [
        (CONFIRMATION, "France Brightlake", False),  # the country leads: it is part of the name
        ("Votre candidature en France", "France", True),  # only a country: matched whole
        ("Votre candidature", "France", False),
        (CONFIRMATION, "Brightlake France Belgique", False),  # at most one country is dropped
        ("Confirmation Pivoine France", "Brightlake France", False),  # a shared country is not
    ],
)
def test_a_country_leading_or_alone_or_shared_keeps_the_result_it_had(
    text: str, company: str, named: bool
):
    assert names_company(text, company) is named


def test_accents_are_stripped() -> None:
    assert slugify("Ingénieur Données") == "ingenieur-donnees"


def test_runs_of_spaces_and_punctuation_become_one_hyphen_none_at_the_ends() -> None:
    assert slugify("  Lead / Dev -- Backend!  ") == "lead-dev-backend"


def test_empty_or_punctuation_only_title_gives_an_empty_slug() -> None:
    assert slugify("") == ""
    assert slugify("!!!") == ""
