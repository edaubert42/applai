"""The scripts the form_filler runs on a file field no tool finds, inside a shadow root (#1312),
in Chromium, on a fictional form built of web components."""

from collections.abc import Callable
from pathlib import Path

import pytest
from playwright.sync_api import Browser, Page

from applai.form.fill_files import COPY_FILES, LIST_FILE_INPUTS
from applai.form.form_filler import SYSTEM_PROMPT
from applai.texts.pdf.printing import run_in_chromium


@pytest.fixture
def cv(tmp_path: Path) -> Path:
    path = tmp_path / "CV_Jeanne_Dupont.pdf"
    path.write_bytes(b"%PDF-1.4 fictif")
    return path


FORM = """<!doctype html><title>Brindille Logistique</title>
<section><h2>Postulez facilement</h2><x-dropzone></x-dropzone></section>
<label>Photo <input type="file" name="photo"></label>
<section><x-title>CV</x-title><x-files><x-dropzone></x-dropzone></x-files></section>
<script>
const shadow = (name, html) => customElements.define(name, class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: "open"}).innerHTML = html; }
});
shadow("x-title", "<style>h2 { color: red }</style><h2><slot></slot> obligatoire</h2>");
shadow("x-files", "<slot></slot>");
shadow("x-dropzone", "<input type='file' hidden>Choisissez un fichier");
for (const zone of document.querySelectorAll("section"))
  zone.addEventListener("change", (event) => {
    const [input] = event.composedPath();
    zone.append(...[...input.files].map((file) => `[${file.name} ${file.size}]`));
  });
</script>"""


def _on_form(steps: Callable[[Page], None]) -> tuple[list[str], int]:
    """What each section shows after the steps on the form, and the inputs added still there."""

    def _run(browser: Browser) -> tuple[list[str], int]:
        page = browser.new_page()
        try:
            page.set_content(FORM)
            steps(page)
            shown = [zone.inner_text() for zone in page.locator("section").all()]
            return shown, page.locator("#applai-file").count()
        finally:
            page.close()

    return run_in_chromium(_run)


def test_a_file_reaches_the_input_of_its_field_inside_a_shadow_root(cv: Path):
    listed: list[str] = []

    def _steps(page: Page) -> None:
        listed.append(page.evaluate(LIST_FILE_INPUTS))
        page.get_by_label("applai file").set_input_files(cv)
        assert page.evaluate(COPY_FILES.replace("INDEX", "2")) == "copied"

    (parsed, resume), left = _on_form(_steps)
    assert listed == [
        "0: Postulez facilement Choisissez un fichier ## 1: Photo"
        " ## 2: CV obligatoire Choisissez un fichier"
    ]
    assert "[CV_Jeanne_Dupont.pdf 15]" in resume
    assert "CV_Jeanne_Dupont.pdf" not in parsed  # the block that only reads a CV holds nothing
    assert left == 0


def test_a_failed_upload_leaves_the_field_as_it_was_and_a_second_try_adds_one_input(cv: Path):
    def _steps(page: Page) -> None:
        page.locator("x-dropzone input").nth(1).set_input_files(cv)
        page.evaluate(LIST_FILE_INPUTS)
        page.evaluate(LIST_FILE_INPUTS)
        assert page.locator("#applai-file").count() == 1
        assert page.evaluate(COPY_FILES.replace("INDEX", "2")) == "no file uploaded"
        held = page.locator("x-dropzone input").nth(1).evaluate("(el) => el.files.length")
        assert held == 1

    shown, left = _on_form(_steps)
    assert (["[" in text for text in shown], left) == ([False, False], 0)  # the site heard nothing


def test_the_form_filler_is_given_both_scripts_for_a_file_input_no_tool_finds():
    assert LIST_FILE_INPUTS in SYSTEM_PROMPT and COPY_FILES in SYSTEM_PROMPT
    assert "When no tool finds the field's file input" in SYSTEM_PROMPT
