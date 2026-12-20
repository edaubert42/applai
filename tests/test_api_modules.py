"""The API's routes live in one module per stage, and no module grows back into a monolith."""

from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[1] / "src" / "applai"
MODULES = ["watch", "offers", "texts", "form", "apply", "applications", "control"]
LIMIT = 500
FROZEN = {"browser.py"}  # over it, frozen in tools/structure_baseline.txt until its rules move out


@pytest.mark.parametrize(
    "path",
    [SOURCE / "app.py", *sorted(p for p in (SOURCE / "api").glob("*.py") if p.name not in FROZEN)],
)
def test_a_module_of_the_api_is_under_the_line_limit(path: Path) -> None:
    lines = len(path.read_text(encoding="utf-8").splitlines())
    assert lines < LIMIT, f"{path.name} has {lines} lines: split it by stage"


@pytest.mark.parametrize("stage", MODULES)
def test_each_stage_has_its_own_router(stage: str) -> None:
    source = (SOURCE / "api" / f"{stage}.py").read_text(encoding="utf-8")
    assert 'router = APIRouter(prefix="/api")' in source
    assert f"app.include_router({'watch_api' if stage == 'watch' else stage}.router)" in (
        SOURCE / "app.py"
    ).read_text(encoding="utf-8")
