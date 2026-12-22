"""Send clicks the submit of the form Filling filled, never another button on the page (ADR 0003),
then reads the site's confirmation: send.js's functions, run in Chromium on fictional pages."""

from pathlib import Path
from typing import Any

import pytest
from playwright.sync_api import Browser

from applai.texts.pdf.printing import run_in_chromium

SEND_JS = Path(__file__).parents[1] / "extension" / "send.js"

# Each click is recorded, and no form is really submitted.
RECORD = """<script>
  window.clicked = [];
  document.addEventListener("click", (e) => {
    const c = e.target.closest("button, input");
    if (c) window.clicked.push((c.textContent || c.value).trim());
  }, true);
  document.addEventListener("submit", (e) => e.preventDefault(), true);
</script>"""
FIELDS = """<label>Nom <input name="nom" value="Jeanne Exemple"></label>
<label>E-mail <input type="email" name="email" value="jeanne@example.org"></label>
<label>CV <input type="file" name="cv"></label>"""


def _apply(buttons: str) -> str:
    """The filled application form, with these controls after its fields."""
    return f'<form id="apply">{FIELDS}{buttons}</form>'


def _submit(html: str) -> tuple[dict[str, Any], list[str]]:
    """submitForm's result on the page, and the labels of the controls clicked."""
    script = SEND_JS.read_text(encoding="utf-8").replace("export ", "")  # globals

    def _run(browser: Browser) -> tuple[dict[str, Any], list[str]]:
        page = browser.new_page()
        try:
            page.set_content(f"{RECORD}<body>{html}</body>")
            page.add_script_tag(content=script)
            return page.evaluate("() => submitForm()"), page.evaluate("() => window.clicked")
        finally:
            page.close()

    return run_in_chromium(_run)


@pytest.mark.parametrize("first", ["Ajouter aux favoris", "Recevoir les offres"])
def test_a_form_before_the_filled_one_never_has_its_submit_clicked(first: str):
    other = f'<form><input type="hidden" name="offre"><button type="submit">{first}</button></form>'
    result, clicked = _submit(other + _apply('<button type="submit">Postuler</button>'))

    assert result["ok"] is True
    assert clicked == ["Postuler"]


def test_a_submit_tied_to_the_filled_form_by_its_form_attribute_is_its_own():
    result, clicked = _submit('<button type="submit">Rechercher</button>' + _apply("")
                              + '<button type="submit" form="apply">Postuler</button>')  # fmt: skip

    assert result["ok"] is True
    assert clicked == ["Postuler"]


@pytest.mark.parametrize("buttons", [
    '<button type="submit">Postuler</button><button>Envoyer</button>',
    '<button type="button">Postuler</button>',  # no submit at all
    '<button type="submit" disabled>Postuler</button><button type="submit" hidden>Envoyer</button>',
], ids=["two", "none", "none-visible"])  # fmt: skip
def test_a_filled_form_without_exactly_one_visible_submit_gets_no_click(buttons: str):
    result, clicked = _submit(_apply(buttons))

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


CLEAR = '<button title="Clear file selection"><svg></svg></button>'  # beside a file attached


@pytest.mark.parametrize("label", ["Submit application", "Envoyer la candidature"])
def test_among_several_submits_the_one_that_names_the_application_is_clicked(label: str):
    """#1302: a Teamtailor form gains a submit that clears the CV once the CV is attached."""
    result, clicked = _submit(_apply(f"{CLEAR}<button>{label}</button>"))

    assert result["ok"] is True
    assert clicked == [label]


@pytest.mark.parametrize(
    "buttons",
    [
        f"{CLEAR}<button disabled>Submit application</button>",  # the upload is not over
        f"{CLEAR}{'<button>Submit application</button>' * 2}",
        f"{CLEAR}<button>Continue</button>",
        f"{CLEAR}<button disabled>Postuler</button>",  # the cross alone can be clicked
        f"{CLEAR}<button hidden>Postuler</button>",
    ],
    ids=["disabled", "twice", "none-named", "unnamed-disabled", "unnamed-hidden"],
)
def test_several_submits_without_one_to_click_that_names_the_application_get_none(buttons: str):
    result, clicked = _submit(_apply(buttons))

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


@pytest.mark.parametrize(
    "label",
    [
        "Envoyer ma candidature",
        "Soumettre votre candidature",
        "Submit application",
        "Submit my application",
    ],
)
def test_a_filled_form_with_no_submit_gets_its_plain_send_button_clicked(label: str):
    others = '<button type="button">Parcourir</button><button type="button">Fermer</button>'
    outside = '<button type="button">Postuler</button>'  # the offer's own, behind the form
    result, clicked = _submit(f"{outside}{_apply(f'{others}<button type=button>{label}</button>')}")

    assert result["ok"] is True
    assert clicked == [label]


@pytest.mark.parametrize(
    "buttons",
    [
        '<button type="button">Envoyer ma candidature</button>' * 2,
        '<button type="button">Envoyer</button>',  # what it sends is not said
        '<button type="button">Submit application with LinkedIn</button>',
        '<button type="button" disabled>Submit application</button>',
        '<button type="button" hidden>Submit application</button>',
        # a submit is there, though it cannot be clicked yet
        '<button disabled>OK</button><button type="button">Submit application</button>',
        '<input type="image" alt="OK"><button type="button">Submit application</button>',
        '<button type="button" title="Submit application">Apply with LinkedIn</button>',
        '<button type="button" aria-label="Apply with LinkedIn">Submit application</button>',
    ],
    ids=[
        *["two", "vague", "elsewhere", "disabled", "hidden", "beside-a-submit", "beside-an-image"],
        *["elsewhere-but-title", "elsewhere-by-label"],
    ],
)
def test_a_plain_button_that_may_not_be_the_send_gets_no_click(buttons: str):
    result, clicked = _submit(_apply(buttons))

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


def test_a_plain_send_button_gets_no_click_beside_an_image_submit_tied_to_its_form():
    plain = _apply('<button type="button">Submit application</button>')
    result, clicked = _submit(plain + '<input type="image" alt="OK" form="apply">')

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


def test_fields_in_two_forms_get_no_plain_button_clicked():
    first = '<form><label>Mot-clé <input name="q"></label>'
    first += '<button type="button">Submit application</button></form>'
    result, clicked = _submit(first + '<form><label>Nom <input name="nom"></label></form>')

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


def test_a_plain_send_button_out_of_the_filled_form_gets_no_click():
    result, clicked = _submit(_apply("") + '<button type="button">Submit application</button>')

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


def test_fields_in_no_form_get_the_one_submit_of_the_page_clicked():
    result, clicked = _submit(f'<div>{FIELDS}<button type="submit">Postuler</button></div>')

    assert result["ok"] is True
    assert clicked == ["Postuler"]


def test_fields_in_no_form_with_two_submits_on_the_page_get_no_click():
    result, clicked = _submit(f'<div>{FIELDS}<button type="submit">Postuler</button></div>'
                              '<input type="submit" value="Rechercher">')  # fmt: skip

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


@pytest.mark.parametrize("bookmark", [
    '<button type="submit">Save job</button>', '<input type="submit" value="Créer une alerte">',
    '<button type="submit" aria-label="Bookmark"><svg></svg></button>',
])  # fmt: skip
def test_a_bookmark_or_alert_submit_inside_the_filled_form_is_never_clicked(bookmark: str):
    result, clicked = _submit(_apply(f'{bookmark}<button type="submit">Apply</button>'))

    assert result["ok"] is True
    assert clicked == ["Apply"]


def test_a_page_with_a_captcha_gets_no_click():
    result, clicked = _submit(_apply('<div class="g-recaptcha"></div><button>Postuler</button>'))

    assert result == {"ok": False, "reason": "captcha"}
    assert clicked == []


@pytest.mark.parametrize(
    ("shown", "confirmed"),
    [
        ("<h1>Data engineer</h1><h2>Candidature envoyée</h2><p>On croise les doigts !</p>", True),
        ("<h1>Data engineer</h1><p>Application submitted</p><p>See you soon</p>", True),
        ("<h1>Data engineer</h1><p hidden>Candidature envoyée</p><p>Champ requis</p>", False),
    ],
    ids=["french", "english", "hidden"],
)
def test_a_confirmation_is_read_as_the_page_shows_it_block_by_block(shown: str, confirmed: bool):
    """#1306: the blocks' texts, glued together, held no « Candidature envoyée » of its own."""
    script = SEND_JS.read_text(encoding="utf-8").replace("export ", "")  # globals

    def _run(browser: Browser) -> bool:
        page = browser.new_page()
        try:
            page.set_content(f"<body>{_apply('<button>Postuler</button>')}</body>")
            page.evaluate("() => addEventListener('submit', (e) => e.preventDefault())")
            page.add_script_tag(content=script)
            before = page.evaluate("() => submitForm().beforeText")
            page.evaluate("(html) => { document.body.innerHTML = html; }", shown)
            return page.evaluate("(before) => isConfirmed('', before)", before)
        finally:
            page.close()

    assert run_in_chromium(_run) is confirmed
