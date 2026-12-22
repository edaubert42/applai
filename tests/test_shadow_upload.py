"""The scripts the form_filler runs on a file field no tool finds, inside a shadow root (#1312),
in Chromium, on a fictional form built of web components."""

from pathlib import Path

from playwright.sync_api import Browser

from applai.form.fill_files import COPY_FILES, LIST_FILE_INPUTS
from applai.form.form_filler import SYSTEM_PROMPT
from applai.texts.pdf.printing import run_in_chromium

FORM = """<!doctype html><title>Brindille Logistique</title>
<section><h2>Postulez facilement</h2><x-dropzone></x-dropzone>
<p>Vos informations sont reprises de votre fichier, et restent modifiables ensuite.</p></section>
<label>Photo <input type="file" name="photo"></label>
<section><h2>CV *</h2><x-files><x-dropzone></x-dropzone></x-files>
<p>Le CV est lu par notre équipe de recrutement, dix mégaoctets au plus.</p></section>
<script>
customElements.define("x-files", class extends HTMLElement {
  connectedCallback() { this.attachShadow({mode: "open"}).innerHTML = "<slot></slot>"; }
});
customElements.define("x-dropzone", class extends HTMLElement {
  connectedCallback() {
    this.attachShadow({mode: "open"}).innerHTML = "<input type='file' hidden>Choisissez un fichier";
  }
});
for (const zone of document.querySelectorAll("section"))
  zone.addEventListener("change", (event) => {
    const [input] = event.composedPath();
    zone.append(...[...input.files].map((file) => `[${file.name} ${file.size}]`));
  });
</script>"""


def test_a_file_reaches_the_input_of_its_field_inside_a_shadow_root(tmp_path: Path):
    cv = tmp_path / "CV_Jeanne_Dupont.pdf"
    cv.write_bytes(b"%PDF-1.4 fictif")

    def _run(browser: Browser) -> tuple[str, list[str], int]:
        page = browser.new_page()
        try:
            page.set_content(FORM)
            listed = page.evaluate(LIST_FILE_INPUTS)
            page.get_by_label("applai file").set_input_files(cv)
            number = next(one for one in listed.split(" ## ") if "CV *" in one).split(":")[0]
            page.evaluate(f"() => {{ {COPY_FILES.replace('INDEX', number)} }}")
            shown = [zone.inner_text() for zone in page.locator("section").all()]
            return listed, shown, page.locator("#applai-file").count()
        finally:
            page.close()

    listed, (parsed, resume), left = run_in_chromium(_run)
    texts = listed.split(" ## ")
    assert [text.split("\n")[0].strip() for text in texts] == [
        "0: Postulez facilement",
        "1: Photo",
        "2: CV *",
    ]  # each with the text of its own block
    assert "[CV_Jeanne_Dupont.pdf 15]" in resume
    assert "CV_Jeanne_Dupont.pdf" not in parsed  # the field that only reads a CV holds nothing
    assert left == 0


def test_the_form_filler_is_given_both_scripts_for_a_file_input_no_tool_finds():
    assert LIST_FILE_INPUTS in SYSTEM_PROMPT and COPY_FILES in SYSTEM_PROMPT
    assert "When no tool finds the field's file input" in SYSTEM_PROMPT
