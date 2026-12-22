"""CLAUDE.md's rules on tests: what a change to a state or to a form-page matcher must cover."""

from pathlib import Path

ROOT = Path(__file__).parents[1]


def _rule(marker: str) -> str:
    tests = (ROOT / "CLAUDE.md").read_text().split("## Tests", 1)[1].split("\n## ", 1)[0]
    bullets = [" ".join(b.split()) for b in tests.split("\n- ") if marker in b]
    assert len(bullets) == 1
    return bullets[0]


def _state_rule() -> str:
    return _rule("enters or restarts")


def _matcher_rule() -> str:
    return _rule("click or tick on a form page")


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
