"""The fictional candidate's CV sources as the tests that tailor or attach a CV want them."""

import io
import shutil
from pathlib import Path

import yaml
from demo_profile import DEMO_DIR
from pypdf import PdfReader

ENGLISH = "We are looking for a data engineer to build the pipelines of our team, with you."
FRENCH = "Nous cherchons une ingénieure data pour construire les pipelines de notre équipe."


def demo_cv_sources(data_dir: Path, *langs: str) -> None:
    """The demo CV sources in the data directory, and the profile naming those of `langs`."""
    shutil.copytree(DEMO_DIR / "cv", data_dir / "cv", dirs_exist_ok=True)
    named = "".join(f"  {lang}: cv/cv_{lang}.yaml\n" for lang in langs)
    profile = data_dir / "profile.yaml"
    profile.write_text(f"{profile.read_text()}cv_sources:\n{named}")


def pdf_text(pdf: bytes) -> str:
    return "\n".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)


def demo_headline(lang: str, contract: str) -> str:
    path = DEMO_DIR / "cv" / f"cv_{lang}.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))["headlines"][contract]
