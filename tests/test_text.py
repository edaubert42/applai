import pytest

from applai.text import fold, names_company, slugify, without_gender_marker

DASH = "\N{EN DASH}"
CONFIRMATION = "Confirmation de votre candidature Brightlake"


def test_the_middle_dot_of_inclusive_writing_separates_no_word() -> None:
    assert fold("Développeur·se") == "developpeurse"


@pytest.mark.parametrize(
    "company",
    ["Brightlake France", "Brightlake en France", "Brightlake in Canada", "Brightlake Royaume-Uni",
     "Brightlake États-Unis", "Brightlake France SAS", "Brightlake SAS",
     "Brightlake EPIC"],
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


@pytest.mark.parametrize("marker", ["H/F/X", "F/H/X", "M/F/X", "h / f / x"])
def test_a_three_part_gender_marker_is_removed_whole_from_a_title(marker: str) -> None:
    title = f"Stage {DASH} Assistant(e) IA {DASH} Northwind {DASH} Mars 2027 {DASH} {marker}"
    bare = f"Stage {DASH} Assistant IA {DASH} Northwind {DASH} Mars 2027"
    assert without_gender_marker(title) == bare


@pytest.mark.parametrize(
    ("title", "bare"),
    [
        (
            "Agentic Coder / Développeur·se augmenté·e par l'IA (H/F)",
            "Agentic Coder / Développeur augmenté par l'IA",
        ),
        ("Directeur·rice·s", "Directeur"),
        ("Chef·fe", "Chef"),
        ("Consultant·e", "Consultant"),
    ],
)
def test_a_title_in_inclusive_writing_with_a_middle_dot_is_put_in_the_masculine_form(
    title: str, bare: str
) -> None:
    assert without_gender_marker(title) == bare


@pytest.mark.parametrize(
    ("title", "bare"),
    [
        ("Ingénieur(e) data H/F", "Ingénieur data"),
        ("Data engineer (F/H)", "Data engineer"),
        ("Lead M/F - Paris", "Lead - Paris"),
        ("Dev R/X", "Dev R/X"),
        ("Data · IA", "Data · IA"),
    ],
)
def test_a_two_part_gender_marker_and_other_slashes_are_unchanged(title: str, bare: str) -> None:
    assert without_gender_marker(title) == bare
