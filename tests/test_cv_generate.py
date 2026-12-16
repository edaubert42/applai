"""The candidate makes a CV for any title, contract, language and photo, outside any application."""

import io
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from pypdf import PdfReader
from test_filling import _client  # type: ignore[import-not-found]  # pyright: ignore[reportPrivateUsage]

from applai.texts import cv

DEMO_DIR = Path(__file__).parents[1] / "demo" / "candidate"
NO_BREAK_SPACE = chr(0xA0)
INTERNSHIP_INTRO = "Je cherche un stage de six mois en ingénierie de la donnée."
PERMANENT_INTRO = "Je cherche un poste durable en ingénierie de la donnée."


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    """The demo candidate's data, its CV source naming an intro for two contracts."""
    directory = tmp_path / "data"
    shutil.copytree(DEMO_DIR, directory)
    _edit(directory, lambda source: source["summaries"].update(
        internship=INTERNSHIP_INTRO, permanent=PERMANENT_INTRO))  # fmt: skip
    return directory


def _edit(data_dir: Path, change: Callable[[dict[str, Any]], object], lang: str = "fr") -> None:
    path = data_dir / "cv" / f"cv_{lang}.yaml"
    source = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(source)
    path.write_text(yaml.safe_dump(source, allow_unicode=True), encoding="utf-8")


def _get(client: TestClient, **query: str) -> Any:
    return client.get("/api/cv", params={
        "title": "AI Engineer", "contract": "internship", "lang": "fr", "photo": "true", **query,
    })  # fmt: skip


def _text(pdf: bytes) -> str:
    pages = PdfReader(io.BytesIO(pdf)).pages
    return "\n".join(page.extract_text() for page in pages).replace(NO_BREAK_SPACE, " ")


def _images(pdf: bytes) -> int:
    return len(re.findall(rb"/Subtype\s*/Image\b", pdf))


def _files(directory: Path) -> list[Path]:
    return sorted(path for path in directory.rglob("*") if path.is_file())


def test_an_internship_cv_has_the_suffixed_headline_the_photo_and_the_contract_intro(
    data_dir: Path,
):
    with _client(data_dir) as client:
        before = _files(data_dir)

        response = _get(client)

        assert _files(data_dir) == before  # nothing is stored
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/pdf"
    assert response.headers["content-disposition"] == 'attachment; filename="CV_Jeanne_Dupont.pdf"'
    assert len(PdfReader(io.BytesIO(response.content)).pages) == 1
    text = _text(response.content)
    assert "AI Engineer · Stage 6 mois" in text.splitlines()
    assert INTERNSHIP_INTRO in text.replace("\n", " ")
    assert _images(response.content) == 1


def test_a_permanent_cv_has_the_bare_title_and_the_permanent_intro_without_photo(data_dir: Path):
    with _client(data_dir) as client:
        response = _get(client, contract="permanent", photo="false")

    assert response.status_code == 200
    text = _text(response.content)
    assert "AI Engineer" in text.splitlines()
    assert PERMANENT_INTRO in text.replace("\n", " ")
    assert INTERNSHIP_INTRO not in text.replace("\n", " ")
    assert _images(response.content) == 0


def test_an_english_apprenticeship_cv_has_its_english_suffix(data_dir: Path):
    _edit(data_dir, lambda source: source["headlines"].update(apprenticeship="Data engineer"), "en")

    with _client(data_dir) as client:
        response = _get(client, contract="apprenticeship", lang="en", photo="false")

    assert response.status_code == 200
    assert "AI Engineer · 12-month apprenticeship" in _text(response.content).splitlines()


@pytest.mark.parametrize(
    ("title", "reason"),
    [
        ("", "empty"),
        ("   ", "empty"),
        ("Ingénieur IA et développeur de pipelines de flux", "over 45 characters"),
        ("Stagiaire IA", "contract word"),
        ("Ingénieur IA H/F", "two forms"),
    ],
)
def test_a_refused_title_is_a_422_with_its_reason_and_nothing_is_rendered(
    data_dir: Path, monkeypatch: pytest.MonkeyPatch, title: str, reason: str
):
    rendered: list[str] = []

    def spy(html: str) -> None:
        rendered.append(html)

    monkeypatch.setattr(cv, "print_pdf", spy)

    with _client(data_dir) as client:
        response = _get(client, title=title)

    assert response.status_code == 422
    assert reason in response.json()["detail"]
    assert rendered == []


@pytest.mark.parametrize("query", [{"contract": "freelance"}, {"lang": "de"}, {"photo": "maybe"}])
def test_a_contract_a_language_or_a_photo_choice_out_of_the_lists_is_a_422(
    data_dir: Path, query: dict[str, str]
):
    with _client(data_dir) as client:
        assert _get(client, **query).status_code == 422


def test_a_source_without_the_contracts_headline_is_an_error_and_a_second_click_renders(
    data_dir: Path,
):
    with _client(data_dir) as client:
        failed = _get(client, contract="apprenticeship")  # the demo source has no such headline
        assert failed.status_code == 500
        assert "headlines.apprenticeship" in failed.json()["detail"]
        assert failed.headers["content-type"].startswith("application/json")

        _edit(data_dir, lambda source: source["headlines"].update(apprenticeship="Data engineer"))
        retried = _get(client, contract="apprenticeship")

    assert retried.status_code == 200
    assert "AI Engineer · Alternance 12 mois" in _text(retried.content).splitlines()


def test_a_missing_photo_is_an_error_and_a_second_click_renders(data_dir: Path):
    photo = data_dir / "cv" / "photo.jpg"
    kept = photo.read_bytes()
    photo.unlink()

    with _client(data_dir) as client:
        failed = _get(client)
        photo.write_bytes(kept)
        retried = _get(client)

    assert failed.status_code == 500
    assert failed.headers["content-type"].startswith("application/json")
    assert retried.status_code == 200


def test_a_title_whose_line_wraps_is_a_422_not_a_file_and_a_shorter_one_renders(data_dir: Path):
    long = "MMMMMMMMM MMMMMMMMM MMMMMMMMM MMMMMMMMM MMMM"  # 45 wide characters, plus the suffix

    with _client(data_dir) as client:
        refused = _get(client, title=long)
        retried = _get(client, title="Ingénieur IA")

    assert len(long) <= 45
    assert refused.status_code == 422
    assert "lines" in refused.json()["detail"]
    assert retried.status_code == 200


def test_a_cv_over_one_page_is_an_error_not_a_file(data_dir: Path):
    _edit(data_dir, lambda source: source["experience"][0]["bullets"].extend(["Un point."] * 60))

    with _client(data_dir) as client:
        response = _get(client)

    assert response.status_code == 500
    assert "pages" in response.json()["detail"]
    assert response.headers["content-type"].startswith("application/json")
