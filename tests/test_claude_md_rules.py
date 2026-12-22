"""CLAUDE.md's rules on tests: what a change to a state, to a form-page matcher, to a reader of
page text or to code that finds an item again must cover."""

from pathlib import Path

ROOT = Path(__file__).parents[1]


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
