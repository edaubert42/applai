"""The tables live in one module per group under applai/models/, and applai.models still exports
every name it exported as one module."""

from pathlib import Path

import pytest

import applai.models

MODELS = Path(applai.models.__file__).parent
EXPORTED = [
    "LOCAL_USER_ID",
    "MOVE_OPTION",
    "Offer",
    "OfferOrigin",
    "OfferState",
    "MailRead",
    "CompanyRating",
    "CompanyReply",
    "AtsSearch",
    "LinkedInRead",
    "LinkedInRequest",
    "LinkedInSearch",
    "Scan",
    "Application",
    "CvChange",
    "DraftAnswer",
    "SendCorrection",
    "ChoiceAnswer",
    "StreetAnswer",
    "StateChange",
    "AgentRun",
    "Triage",
    "Label",
    "WritingRule",
    "Supervision",
    "Base",
]


def test_models_is_a_package_of_modules_under_500_lines() -> None:
    modules = sorted(MODELS.glob("*.py"))
    assert modules != [MODELS / "__init__.py"]
    assert {path.name for path in modules} >= {"base.py", "offers.py", "watch.py", "runs.py"}
    for path in modules:
        assert len(path.read_text().splitlines()) < 500, path.name


@pytest.mark.parametrize("name", EXPORTED)
def test_every_name_is_still_imported_from_applai_models(name: str) -> None:
    assert hasattr(applai.models, name)


def test_the_package_defines_every_table_once() -> None:
    tables = applai.models.Base.metadata.tables
    assert len(tables) == 26
    assert not (MODELS.parent / "models.py").exists()
