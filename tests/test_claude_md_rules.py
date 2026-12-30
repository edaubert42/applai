"""CLAUDE.md's rules on tests: what a change to a state, to a form-page matcher, to a reader of
page text, to code that finds an item again, to code that decides from the words of an ad or a mail
or to a message shown to the candidate must cover; and GLOSSARY.md's French labels."""

import json
import re
from pathlib import Path

ROOT = Path(__file__).parents[1]
# (term, label): why GLOSSARY.md gives a label that no screen shows.
NOT_ON_SCREEN = {
    ("Level", "Niveau"): "Insights names each level (« Offre », « Réponses »…), never the word",
    ("Base letter", "Lettre de base"): "a file of the data directory, with no screen",
    ("Validated sentence", "Phrase validée"): "no screen shows the validated sentences",
    ("Replay", "Rejeu"): "the public demo's banner says « Démo »",
}


def _said(text: str) -> str:
    return " ".join(text.replace("\N{RIGHT SINGLE QUOTATION MARK}", "'").split())


def _unshown(root: Path) -> list[tuple[str, str]]:
    """The French labels of GLOSSARY.md's entry lines that no text on screen holds as whole words,
    in any case. The texts are the values of the two French dictionaries, web app and extension."""
    web = json.loads((root / "frontend/src/locales/fr.json").read_text(encoding="utf-8"))
    script = (root / "extension/locales/fr.js").read_text(encoding="utf-8")
    side = json.loads(script.removeprefix("export default ").rstrip().removesuffix(";"))
    texts = [_said(text) for text in (*web.values(), *side.values())]
    return [
        (entry[1], label)
        for line in (root / "GLOSSARY.md").read_text(encoding="utf-8").splitlines()
        if (entry := re.match(r"\*\*(.+?)\*\*", line))
        for label in map(_said, re.findall(r"«([^»]*)»", line))
        if not any(re.search(rf"(?<!\w){re.escape(label)}(?!\w)", text, re.I) for text in texts)
    ]


def _rule(marker: str) -> str:
    tests = (ROOT / "CLAUDE.md").read_text().split("## Tests", 1)[1].split("\n## ", 1)[0]
    bullets = [" ".join(b.split()) for b in tests.split("\n- ") if marker in b]
    assert len(bullets) == 1
    return bullets[0]


def _state_rule() -> str:
    return _rule("enters or restarts")


def _page_text_rule() -> str:
    return _rule("form page's text")


def _matcher_rule() -> str:
    return _rule("click or tick on a form page")


def _found_again_rule() -> str:
    return _rule("finds again an item read earlier")


def _message_rule() -> str:
    return _rule("a message shown to the candidate")


def _free_text_rule() -> str:
    return _rule("words of an ad or a mail")


def test_a_message_lists_every_case_that_shows_it_and_every_screen_that_reads_it():
    rule = _message_rule()
    assert "adds, rewords or reuses" in rule
    assert "adds a value that an existing one is shown for" in rule
    assert "lists every cause and state that shows it" in rule
    assert "every screen that reads it (web app and side panel)" in rule


def test_a_case_the_message_is_untrue_for_gets_its_own_sentence():
    rule = _message_rule()
    assert "the sentence is true and the next step it names works" in rule
    assert "else that case gets its own sentence" in rule


def test_each_case_of_a_message_has_its_test_through_the_public_interface():
    assert "One test per case, through the public interface" in _message_rule()


def test_an_item_read_earlier_is_found_again_by_a_key_no_other_item_shares():
    rule = _found_again_rule()
    assert "a key that no other item shares" in rule
    assert "still holds after a redraw or a new draft" in rule
    assert "never by its label, its position or part of its name alone" in rule


def test_its_test_uses_look_alike_items_or_a_list_that_changes():
    rule = _found_again_rule()
    assert "two items that look alike" in rule
    assert "a list that changes between the read and the write" in rule
    assert "asserts that only the intended item is read or written" in rule


def test_a_change_to_what_is_clicked_or_ticked_tests_each_near_miss():
    rule = _matcher_rule()
    assert "tests each one through the public interface" in rule
    for near_miss in (
        "a refusal or unrelated sentence with the same words",
        "another kind of send control",
        "a neighbouring button",
        "several matching controls with none named",
    ):
        assert near_miss in rule


def test_when_unsure_the_control_is_left_alone_and_nothing_reads_as_success():
    rule = _matcher_rule()
    assert "When unsure, the code leaves the control alone" in rule
    assert "the result does not read as success" in rule


def test_code_that_decides_from_the_words_of_an_ad_or_a_mail_has_a_rule():
    rule = _free_text_rule()
    assert "decides something from the words of an ad or a mail" in rule
    assert "first lists, and tests through the public interface" in rule


def test_the_same_words_in_another_sense_or_about_something_else_are_tested():
    rule = _free_text_rule()
    assert "the same words used in another sense" in rule
    assert "the same words about someone or something else" in rule


def test_written_variants_of_the_wanted_phrase_are_tested():
    rule = _free_text_rule()
    assert "the ways the wanted phrase is written" in rule
    for variant in ("order", "accents", "middle dot", "line break", "non-breaking space"):
        assert variant in rule


def test_code_unsure_of_what_the_words_say_decides_nothing():
    assert "When unsure, the code decides nothing" in _free_text_rule()


def test_the_rule_names_retry_reopen_restart_and_the_lock_as_paths_to_test():
    rule = _state_rule()
    for path in ("retry", "reopen", "restart", "lock"):
        assert path in rule
    assert "one test per path the changed value can reach" in rule
    assert "stale value" in rule and "does not read as success" in rule


def test_the_rule_asks_the_pr_to_list_the_paths_it_covers():
    assert "lists the paths it covers in its description or tests" in _state_rule()


def test_a_path_the_change_cannot_reach_is_named_in_the_pr_not_tested():
    assert "gets no new test: the PR names it in one line with why" in _state_rule()


def test_page_text_is_read_with_shadow_roots_and_slotted_text():
    assert "shadow roots and slotted text included" in _page_text_rule()


def test_style_and_script_text_is_never_page_text():
    assert "`<style>` and `<script>` text (SVG ones too) never" in _page_text_rule()


def test_two_compared_page_texts_are_read_the_same_way():
    assert "two compared texts read the same way" in _page_text_rule()


def test_the_test_of_a_page_text_reader_has_a_shadow_root_a_slot_and_a_style():
    assert "its test uses a page with a shadow root, a slot and a `<style>`" in _page_text_rule()


def test_applai_s_own_buttons_go_by_their_english_name_and_a_site_s_words_stay_as_written():
    rules = (ROOT / "CLAUDE.md").read_text().split("## Rules", 1)[1].split("\n## ", 1)[0]
    [rule] = [b for b in rules.split("\n- ") if b.startswith("**One English name per thing.**")]
    assert "never by their French label" in rule
    assert "once in the issue's `## Labels`" in rule
    assert "Words read in an ad, a mail or a site's form are data: quote them as written" in rule
    assert "\n## Labels\n" in (ROOT / ".github/ISSUE_TEMPLATE/task.md").read_text()


def test_the_glossary_tells_take_over_from_resume_by_the_labels_on_screen():
    glossary = (ROOT / "GLOSSARY.md").read_text()
    for term, label, shown_in in (
        ("Take over", "Reprendre la main", "extension/locales/fr.js"),
        ("Resume", "Reprendre la candidature", "frontend/src/locales/fr.json"),
    ):
        [entry] = [line for line in glossary.splitlines() if line.startswith(f"**{term}**")]
        assert label in entry and label in (ROOT / shown_in).read_text()


def _screens(tmp_path: Path, glossary: str, web: str = "", extension: str = "") -> Path:
    for name, text in {
        "GLOSSARY.md": glossary,
        "frontend/src/locales/fr.json": json.dumps({"web": web}),
        "extension/locales/fr.js": f"export default {json.dumps({'side': extension})};\n",
    }.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text, encoding="utf-8")
    return tmp_path


def test_a_glossary_label_no_screen_shows_is_named_with_its_term(tmp_path: Path):
    glossary = (
        "**Offer** (« Offre »):\n**Triage** (« Tri »):\n**Prep sheet** (« Fiche d'entretien »):\n"
        "**Take over** (« Reprendre la main »):\nBody lines name « Échange » without a label.\n"
        "**Watch** (« Veille »):\n"
    )
    curly = "Fiche d\N{RIGHT SINGLE QUOTATION MARK}entretien"
    root = _screens(tmp_path, glossary, "Offre · Trié par · la veille", curly)
    assert _unshown(root) == [("Triage", "Tri"), ("Take over", "Reprendre la main")]


def test_each_of_an_entry_s_two_labels_is_checked(tmp_path: Path):
    glossary = "**Resume** (« Reprendre », « Reprendre la candidature »):\n"
    root = _screens(tmp_path, glossary, web="Reprendre")
    assert _unshown(root) == [("Resume", "Reprendre la candidature")]


def test_a_label_only_in_a_comment_or_a_test_of_the_extension_is_not_shown(tmp_path: Path):
    root = _screens(tmp_path, "**Take over** (« Reprendre la main »):\n")
    (root / "extension/lock.js").write_text("// « Reprendre la main »\n", encoding="utf-8")
    (root / "extension/lock.test.js").write_text('"Reprendre la main";\n', encoding="utf-8")
    assert _unshown(root) == [("Take over", "Reprendre la main")]


def test_every_french_label_of_the_glossary_is_one_a_screen_shows():
    assert set(_unshown(ROOT)) == set(NOT_ON_SCREEN)
