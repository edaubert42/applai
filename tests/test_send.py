"""Send clicks the submit of the form Filling filled, never another button on the page (ADR 0003),
then reads the site's confirmation: send.js's functions, run in Chromium on fictional pages."""

import json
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
    const c = e.composedPath().find((el) => el.matches?.("button, input")); // in a shadow root too
    const slotted = c?.getRootNode().host?.textContent; // its label, outside the shadow root
    if (c) window.clicked.push((c.textContent || c.value || slotted).trim());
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


# Fields and buttons in nested shadow roots, in no form, each label slotted into its component.
SHADOW_FIELDS = "<x-field>Nom</x-field><x-field>E-mail</x-field>"
SENT_BY = "<x-button>Envoyer</x-button>"


def _in_shadow(inside: str, outside: str = "") -> str:
    """A page of web components: inside is in x-form's shadow root, outside in none."""
    return f"""{outside}<x-form></x-form><script>
const shadow = (name, html) => customElements.define(name, class extends HTMLElement {{
  connectedCallback() {{ this.attachShadow({{mode: "open"}}).innerHTML = html; }}
}});
shadow("x-field", "<label><slot></slot> <input value='Jeanne Exemple'></label>");
shadow("x-button", "<style>i {{}}</style><button type='button'><slot></slot></button>");
shadow("x-wrap", "<form><slot></slot></form>");
shadow("x-toast", "Candidature envoyée");
shadow("x-form", {json.dumps(inside)});
</script>"""


@pytest.mark.parametrize(
    "label", ["Envoyer", "Submit", "Envoyer ma candidature", "Submit application"]
)
def test_a_form_in_shadow_roots_and_in_no_form_gets_its_one_send_button_clicked_once(label: str):
    """#1335: SmartRecruiters' form, its button of type button and its label slotted."""
    others = "<x-button>Retour</x-button><button hidden>Envoyer</button>"
    page = _in_shadow(f"{SHADOW_FIELDS}{others}<x-button>{label}</x-button>")
    result, clicked = _submit(page)

    assert result["ok"] is True
    assert clicked == [label]


@pytest.mark.parametrize(
    "buttons",
    [
        SENT_BY * 2,
        f"{SENT_BY}<x-button>Submit application</x-button>",
        f"{SENT_BY}<button disabled>Envoyer</button>",
        "<button disabled>Envoyer</button>",
        '<button aria-disabled="true">Envoyer</button>',
        "<button hidden>Envoyer</button>",
        '<button style="visibility: hidden">Envoyer</button>',
        f'<div aria-hidden="true">{SENT_BY}</div>',
        "<x-button>Envoyer un message</x-button>",
        "<x-button>Envoyer à un ami</x-button>",
        "<x-button>Submit a request</x-button>",
        '<button aria-label="Envoyer à un ami">Envoyer</button>',
        '<button title="Envoyer un message">Envoyer</button>',
        '<button aria-label="Envoyer"><svg></svg></button>',  # a chat's: no label is seen
        "<x-button>Suivant</x-button>",
        f"<form>{SENT_BY}</form>",
    ],
    ids=[
        *["two", "two-labels", "two-one-disabled", "disabled", "aria-disabled", "hidden"],
        *["invisible", "hidden-around", "message", "friend", "request", "aria-label", "title"],
        *["icon", "next", "in-a-form"],
    ],
)
def test_a_form_in_shadow_roots_without_one_sure_send_button_gets_no_click(buttons: str):
    result, clicked = _submit(_in_shadow(SHADOW_FIELDS + buttons))

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


@pytest.mark.parametrize(
    ("inside", "outside"),
    [
        (SHADOW_FIELDS, '<label>Mot-clé <input name="q"></label>'),
        (SHADOW_FIELDS, '<form><input name="q"></form>'),
        (f"{SHADOW_FIELDS}<form><input name='q'></form>", ""),
        (f"{SHADOW_FIELDS}<form><x-field>Ville</x-field></form>", ""),
        (f"{SHADOW_FIELDS}<x-wrap><x-field>Ville</x-field></x-wrap>", ""),
        (f"{SHADOW_FIELDS}<form><input type='file' hidden></form>", ""),
        (f"{SHADOW_FIELDS}<form><input name='q' disabled></form>", ""),
        ("", ""),
    ],
    ids=[
        *["outside", "outside-in-a-form", "in-a-form", "nested-in-a-form", "slotted"],
        *["hidden-in-a-form", "disabled-in-a-form", "no-field"],
    ],
)
def test_a_button_in_a_shadow_root_gets_no_click_unless_every_field_is_in_one_and_in_no_form(
    inside: str, outside: str
):
    result, clicked = _submit(_in_shadow(inside + SENT_BY, outside))

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


@pytest.mark.parametrize(
    "outside",
    [
        '<form><input type="file" name="cv" style="display: none"></form>',
        '<input name="q" disabled>',
        "<select hidden></select>",
    ],
    ids=["dropzone", "disabled", "hidden"],
)
def test_a_field_outside_shadow_roots_though_not_shown_leaves_their_buttons_alone(outside: str):
    result, clicked = _submit(_in_shadow(SHADOW_FIELDS + SENT_BY, outside))

    assert result == {"ok": False, "reason": "no_button"}
    assert clicked == []


def test_a_form_outside_shadow_roots_is_sent_by_its_own_submit_beside_a_button_in_one():
    form = _apply('<button type="submit">Postuler</button>')
    result, clicked = _submit(_in_shadow(SHADOW_FIELDS + SENT_BY, form))

    assert result["ok"] is True
    assert clicked == ["Postuler"]


@pytest.mark.parametrize("outside", ["", _apply("<button>Postuler</button>")])
def test_a_captcha_in_a_shadow_root_gets_no_click(outside: str):
    captcha = '<div class="h-captcha"></div>'
    result, clicked = _submit(_in_shadow(f"{SHADOW_FIELDS}{captcha}{SENT_BY}", outside))

    assert result == {"ok": False, "reason": "captcha"}
    assert clicked == []


@pytest.mark.parametrize(
    "form",
    [_apply("<button>Postuler</button>"), _in_shadow(SHADOW_FIELDS + SENT_BY)],
    ids=["form", "shadow-roots"],
)
@pytest.mark.parametrize(
    ("shown", "confirmed"),
    [
        ("<h1>Data engineer</h1><h2>Candidature envoyée</h2><p>On croise les doigts !</p>", True),
        ("<h1>Data engineer</h1><p>Application submitted</p><p>See you soon</p>", True),
        ("<h1>Data engineer</h1><p hidden>Candidature envoyée</p><p>Champ requis</p>", False),
    ],
    ids=["french", "english", "hidden"],
)
def test_a_confirmation_is_read_as_the_page_shows_it_block_by_block(
    shown: str, confirmed: bool, form: str
):
    """#1306: the blocks' texts, glued together, held no « Candidature envoyée » of its own."""
    script = SEND_JS.read_text(encoding="utf-8").replace("export ", "")  # globals

    def _run(browser: Browser) -> bool:
        page = browser.new_page()
        try:
            page.set_content(f"<body>{form}</body>")
            page.evaluate("() => addEventListener('submit', (e) => e.preventDefault())")
            page.add_script_tag(content=script)
            sent = page.evaluate("() => submitForm()")
            assert sent["ok"] is True
            page.evaluate("(html) => { document.body.innerHTML = html; }", shown)
            return page.evaluate("(before) => isConfirmed('', before)", sent["beforeText"])
        finally:
            page.close()

    assert run_in_chromium(_run) is confirmed


# Bare text under visibility: hidden: laid out, though not seen.
INVISIBLE_TOAST = '<x-toast style="visibility: hidden"></x-toast>'
INVISIBLE_TEXT = '<div style="display: contents; visibility: hidden">Candidature envoyée</div>'


@pytest.mark.parametrize(
    ("before", "shown", "confirmed"),
    [
        ("", "<h2>Candidature envoyée</h2>", True),
        ("", "Application submitted", True),
        ("", '<div style="display: contents"><p>Candidature envoyée</p></div>', True),
        ("", "<x-wrap><p>Candidature envoyée</p></x-wrap>", True),
        ("", "<p hidden>Candidature envoyée</p><p>Champ requis</p>", False),
        ("", '<div hidden>Candidature <b style="display: contents">envoyée</b></div>', False),
        ("<p>Merci de remplir ce formulaire</p>", "<p>Merci de remplir ce formulaire</p>", False),
        ("<p>Merci de votre intérêt</p>", "<p>Merci de votre intérêt</p>", False),
        ("", "<p>Merci de renseigner ce champ</p>", False),
        ("", "<p>Champ requis : merci de nous l&rsquo;indiquer</p>", False),
        ("", "<p>Merci d'indiquer votre ville</p>", False),
        ("", "<p>Merci de votre candidature</p>", True),
        ("", "<p>Merci d&rsquo;avoir postulé</p>", True),
        ("", "<p>Merci de nous avoir écrit</p>", True),
        ("", "<p>Merci !</p>", True),
        ("<p>Merci de remplir ce formulaire</p>", "<p>Merci pour votre envoi</p>", True),
        ("", INVISIBLE_TOAST, False),
        (INVISIBLE_TOAST, "<x-toast></x-toast>", True),
        ("", INVISIBLE_TEXT, False),
        (INVISIBLE_TEXT, "Candidature envoyée", True),
    ],
    ids=[
        *["block", "bare-text", "contents", "nested", "hidden", "hidden-around", "there-before"],
        *["thanks-before", "field-error", "field-error-us", "field-error-d", "thanks-for-yours"],
        *["thanks-for-applying", "thanks-for-writing", "thanks", "request-before"],
        *["invisible-toast", "toast-revealed", "invisible-text", "text-revealed"],
    ],
)
def test_a_confirmation_shown_in_the_forms_shadow_root_is_read(
    before: str, shown: str, confirmed: bool
):
    script = SEND_JS.read_text(encoding="utf-8").replace("export ", "")  # globals

    def _run(browser: Browser) -> bool:
        page = browser.new_page()
        try:
            page.set_content(f"<body>{_in_shadow(SHADOW_FIELDS + SENT_BY + before)}</body>")
            page.add_script_tag(content=script)
            sent = page.evaluate("() => submitForm()")
            assert sent["ok"] is True
            replace = "(html) => { document.querySelector('x-form').shadowRoot.innerHTML = html; }"
            page.evaluate(replace, shown)
            return page.evaluate(
                "([text, shadows]) => isConfirmed('', text, null, shadows)",
                [sent["beforeText"], sent["shadows"]],
            )
        finally:
            page.close()

    assert run_in_chromium(_run) is confirmed
