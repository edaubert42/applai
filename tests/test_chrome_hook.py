"""The hook that holds a filling agent to its one tab and its form's site (ADR 0011): the
settings file applAI passes to `claude -p --chrome` is written, then its hook command runs on
recorded Claude in Chrome tool calls, allowed and refused, no browser needed. It tells the real
applAI, served on a free port, its agent's tab, and lets the agent act there only once the
extension reported the tab locked against sending."""

import base64
import json
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest
from chrome_hook_agent import (
    AGENT_TAB,
    BLANK_TAB,
    CHROME,
    FORM,
    OFFER,
    OFFER_HOSTS,
    OTHER_TAB,
    PNG,
    SCREENSHOT,
    Agent,
    Applai,
    allowed,
    screenshot,
)
from chrome_hook_agent import applai as applai  # fixture
from demo_profile import profile_without_cv_sources

from applai.chrome.settings import UPLOADS, WORKDIR
from applai.form.fill_files import CV, LETTER_PDF, file_path

LINKEDIN = "https://www.linkedin.com/jobs/view/4012345678/"
JOBTEASER = "https://www.jobteaser.com/fr/job-offers/5c1e-chef-de-quai"
EMPLOYER_FORM = "https://carrieres.brindille-logistique.example.org/postuler/chef-de-quai"


@pytest.fixture
def agent(tmp_path: Path, applai: Applai) -> Agent:
    return Agent(tmp_path / "run", applai)


def test_the_settings_hook_every_claude_in_chrome_call_and_only_those(agent: Agent) -> None:
    for name in ("navigate", "computer", "tabs_create_mcp", "browser_batch", "switch_browser"):
        assert agent.hook("PreToolUse", CHROME + name) is not None
    assert agent.hook("PreToolUse", "Bash") is None
    assert allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, [(BLANK_TAB, "")]))


def test_the_settings_run_the_hook_from_its_path_in_applai_chrome(agent: Agent) -> None:
    command = agent.hook("PreToolUse", CHROME + "navigate")

    assert command == [sys.executable, "-I", "-m", "applai.chrome.hook", str(agent.state_path)]
    refused = agent.run("PreToolUse", CHROME + "navigate", {"tool_input": {"url": OFFER}})
    assert not allowed(refused)  # the hook ran from that path, and decided
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))


def test_the_agent_may_open_one_tab_and_no_second(agent: Agent) -> None:
    agent.open_tab()

    second = agent.call("tabs_create_mcp", tabs=[(AGENT_TAB, FORM), (OTHER_TAB, "")])

    assert not allowed(second)
    assert str(AGENT_TAB) in second.stderr


def test_two_tabs_opened_at_once_let_only_one_through(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    command = agent.hook("PreToolUse", CHROME + "tabs_create_mcp")
    assert command is not None
    payload = json.dumps(
        {"hook_event_name": "PreToolUse", "tool_name": CHROME + "tabs_create_mcp", "tool_input": {}}
    )
    runs = [
        subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        for _ in range(4)
    ]
    for run in runs:
        run.communicate(payload, timeout=30)

    assert sorted(run.returncode for run in runs) == [0, 2, 2, 2]


def test_a_failed_tab_creation_may_be_retried(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    assert allowed(agent.call("tabs_create_mcp"))
    failure = agent.run("PostToolUseFailure", CHROME + "tabs_create_mcp", {"tool_input": {}})
    assert failure.returncode == 0, failure.stderr

    assert allowed(
        agent.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (AGENT_TAB, "chrome://newtab/")])
    )
    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))
    agent.run("PostToolUseFailure", CHROME + "tabs_create_mcp", {"tool_input": {}})
    assert not allowed(agent.call("tabs_create_mcp"))  # a failure later changes nothing


def test_a_call_on_another_tab_or_on_none_is_refused_naming_the_agents_tab(agent: Agent) -> None:
    agent.open_tab()

    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))
    assert allowed(agent.call("computer", {"action": "screenshot", "tabId": AGENT_TAB}))
    refused = [
        agent.call("computer", {"action": "screenshot", "tabId": BLANK_TAB}),
        agent.call("navigate", {"url": FORM, "tabId": OTHER_TAB}),
        agent.call("navigate", {"url": FORM}),
        agent.call("read_page", {"tabId": str(AGENT_TAB)}),
        agent.call("switch_browser"),
        agent.call(
            "browser_batch",
            {"actions": [{"name": "get_page_text", "input": {"tabId": AGENT_TAB}}]},
        ),
    ]
    for result in refused:
        assert not allowed(result)
        assert f"tab {AGENT_TAB}" in result.stderr


def test_no_call_on_a_tab_passes_before_the_agent_opened_its_own(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {"createIfEmpty": True}, [(BLANK_TAB, "")]))

    refused = agent.call("navigate", {"url": FORM, "tabId": BLANK_TAB})

    assert not allowed(refused)
    assert "tabs_create_mcp" in refused.stderr


def test_a_tab_the_hook_cannot_tell_apart_stays_refused(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    assert allowed(
        agent.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (AGENT_TAB, ""), (OTHER_TAB, "")])
    )

    assert not allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))
    assert not allowed(agent.call("navigate", {"url": FORM, "tabId": OTHER_TAB}))


def test_a_tab_opened_before_any_tab_context_is_refused(agent: Agent) -> None:
    refused = agent.call("tabs_create_mcp", tabs=[(AGENT_TAB, "")])

    assert not allowed(refused)
    assert "tabs_context_mcp" in refused.stderr


def test_the_agents_tab_known_only_from_a_later_tab_context_is_its_own(agent: Agent) -> None:
    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "")]))
    assert allowed(agent.call("tabs_create_mcp"))  # an answer that lists no tab
    assert not allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))

    assert allowed(agent.call("tabs_context_mcp", {}, [(BLANK_TAB, ""), (AGENT_TAB, "")]))

    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))


def test_a_navigation_off_the_forms_host_is_refused(agent: Agent) -> None:
    agent.open_tab()

    for url in (FORM, "jobs.lever.co/brindille-logistique/4f2a/apply", "back", "forward"):
        assert allowed(agent.call("navigate", {"url": url, "tabId": AGENT_TAB})), url
    for url in (
        OFFER,
        "https://lever.co/",
        "https://jobs.lever.co.example.org/apply",
        "javascript:document.forms[0].submit()",
        "file:///etc/hosts",
        "//example.org/",
    ):
        refused = agent.call("navigate", {"url": url, "tabId": AGENT_TAB})
        assert not allowed(refused), url
        assert "jobs.lever.co" in refused.stderr


@pytest.mark.parametrize("offer", [LINKEDIN, JOBTEASER])
def test_a_linkedin_or_jobteaser_offer_allows_its_page_and_postuler_target(
    tmp_path: Path, applai: Applai, offer: str
) -> None:
    no_form = Agent(tmp_path / "no-form", applai, form_url=None, offer_url=offer)
    no_form.open_tab()
    employer = Agent(tmp_path / "employer", applai, form_url=EMPLOYER_FORM, offer_url=offer)
    employer.open_tab()

    assert allowed(no_form.call("navigate", {"url": offer, "tabId": AGENT_TAB}))
    assert not allowed(no_form.call("navigate", {"url": EMPLOYER_FORM, "tabId": AGENT_TAB}))
    for url in (offer, EMPLOYER_FORM):
        assert allowed(employer.call("navigate", {"url": url, "tabId": AGENT_TAB})), url


def test_another_sites_offer_page_is_allowed_only_without_a_form_url_and_nothing_else(
    tmp_path: Path, applai: Applai
) -> None:
    no_form = Agent(tmp_path / "no-form", applai, form_url=None, offer_url=OFFER)
    no_form.open_tab()
    with_form = Agent(tmp_path / "with-form", applai, form_url=FORM, offer_url=OFFER)
    with_form.open_tab()

    assert allowed(no_form.call("navigate", {"url": OFFER, "tabId": AGENT_TAB}))
    for url in (FORM, EMPLOYER_FORM, LINKEDIN, "https://example.org/"):
        refused = no_form.call("navigate", {"url": url, "tabId": AGENT_TAB})
        assert not allowed(refused), url
        assert "brindille-logistique.example.org" in refused.stderr
    assert not allowed(with_form.call("navigate", {"url": OFFER, "tabId": AGENT_TAB}))


def test_only_the_blank_tab_of_a_new_group_may_be_closed(agent: Agent) -> None:
    assert allowed(
        agent.call("tabs_context_mcp", {}, [(BLANK_TAB, "chrome://newtab/"), (OTHER_TAB, OFFER)])
    )
    assert allowed(
        agent.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (OTHER_TAB, OFFER), (AGENT_TAB, "")])
    )

    for tab in (AGENT_TAB, OTHER_TAB, 999):
        assert not allowed(agent.call("tabs_close_mcp", {"tabId": tab})), tab
    assert allowed(agent.call("tabs_close_mcp", {"tabId": BLANK_TAB}))


def test_an_unreadable_call_or_state_is_refused_and_moves_nothing(agent: Agent) -> None:
    agent.open_tab()
    command = agent.hook("PreToolUse", CHROME + "navigate")
    assert command is not None
    state = Path(command[-1])
    kept = state.read_text()

    garbled = subprocess.run(command, input="{not json", capture_output=True, text=True)

    assert garbled.returncode == 2
    assert "tab guard" in garbled.stderr
    assert state.read_text() == kept
    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))

    state.write_text("{broken")
    refused = agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB})
    assert not allowed(refused)
    assert "tab guard" in refused.stderr


CLICK = {"action": "left_click", "coordinate": [640, 410], "tabId": AGENT_TAB}


def test_the_hook_tells_applai_the_tab_its_agent_opened(agent: Agent, applai: Applai) -> None:
    assert applai.locks() == []

    agent.open_tab(locked=False)

    assert applai.locks() == [
        {"application_id": applai.application_id, "tab_id": AGENT_TAB, "set": False, **OFFER_HOSTS}
    ]


def test_until_the_extension_locked_the_tab_only_navigate_passes_then_the_agent_waits(
    agent: Agent, applai: Applai
) -> None:
    assert allowed(
        agent.call("tabs_context_mcp", {"createIfEmpty": True}, [(BLANK_TAB, "chrome://newtab/")])
    )
    assert allowed(
        agent.call("tabs_create_mcp", tabs=[(BLANK_TAB, ""), (AGENT_TAB, "chrome://newtab/")])
    )
    agent.edit_state(lock_within_s=0.3)

    assert allowed(agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB}))
    assert allowed(agent.call("tabs_context_mcp", {}))
    assert allowed(agent.call("tabs_close_mcp", {"tabId": BLANK_TAB}))
    refused = agent.call("computer", CLICK)
    assert not allowed(refused)
    assert "wait" in refused.stderr
    applai.lock("/set")

    assert allowed(agent.call("computer", CLICK))
    assert allowed(agent.call("find", {"query": "Envoyer", "tabId": AGENT_TAB}))


def test_a_call_waits_for_the_lock_the_extension_sets_meanwhile(
    agent: Agent, applai: Applai
) -> None:
    agent.open_tab(locked=False)
    command = agent.hook("PreToolUse", CHROME + "computer")
    assert command is not None
    payload = {"hook_event_name": "PreToolUse", "tool_name": CHROME + "computer"}
    waiting = subprocess.Popen(command, stdin=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    time.sleep(0.5)
    applai.lock("/set")

    _, stderr = waiting.communicate(json.dumps(payload | {"tool_input": CLICK}), timeout=30)

    assert waiting.returncode == 0, stderr


def test_once_applai_holds_the_lock_failure_the_agent_is_stopped_and_stays_stopped(
    agent: Agent, applai: Applai
) -> None:
    agent.open_tab()
    applai.lock("/failure")

    for call in ("computer", "navigate", "tabs_context_mcp"):
        stopped = agent.call(call, CLICK | {"url": FORM})
        assert stopped.returncode == 0, stopped.stderr
        answer = json.loads(stopped.stdout)
        assert answer["continue"] is False
        assert "lock" in answer["stopReason"]
        assert answer["hookSpecificOutput"]["permissionDecision"] == "deny"
    assert applai.stored() == ("answers_checked", "fill_lock_failed")  # never cleared by the hook
    assert applai.locks() == []


def test_once_final_validation_lifted_the_lock_every_call_of_the_agent_is_refused(
    agent: Agent, applai: Applai
) -> None:
    agent.open_tab()
    applai.validate()

    for name, tool_input in (
        ("computer", CLICK),
        ("navigate", {"url": FORM, "tabId": AGENT_TAB}),
        ("tabs_context_mcp", {}),
    ):
        refused = agent.call(name, tool_input)
        assert not allowed(refused), name
        assert "final validation" in refused.stderr


def test_an_applai_that_cannot_be_reached_refuses_the_call_and_a_retry_tells_it_once(
    agent: Agent, applai: Applai
) -> None:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        closed = f"http://127.0.0.1:{free.getsockname()[1]}"
    agent.edit_state(applai=closed)
    agent.open_tab(locked=False)  # its post failed: the tab is known, applAI does not know it

    refused = agent.call("navigate", {"url": FORM, "tabId": AGENT_TAB})

    assert not allowed(refused)
    assert "applAI" in refused.stderr
    assert applai.locks() == []
    agent.edit_state(applai=applai.url, lock_within_s=0.3)
    assert not allowed(agent.call("computer", CLICK))  # applAI told now; not locked yet: wait
    applai.lock("/set")
    assert allowed(agent.call("computer", CLICK))
    assert applai.locks() == [  # told once: a second post would have unset the lock
        {"application_id": applai.application_id, "tab_id": AGENT_TAB, "set": True, **OFFER_HOSTS}
    ]


CV_NAME, LETTER_NAME = "CV_Jeanne_Dupont.pdf", "Lettre_de_motivation_Jeanne_Dupont.pdf"


def upload(*paths: object) -> dict[str, Any]:
    """A recorded Claude in Chrome file upload on the agent's tab."""
    return {"paths": list(paths), "ref": "ref_42", "tabId": AGENT_TAB}


def test_a_run_attaches_only_the_cv_and_letter_it_copied_under_their_served_names(
    tmp_path: Path, applai: Applai
) -> None:
    data = tmp_path / "data"
    (data / "cv").mkdir(parents=True)
    (data / "profile.yaml").write_text(
        f"{profile_without_cv_sources()}\ncv: cv/jeanne-dupont.pdf\n"
    )
    (data / "cv" / "jeanne-dupont.pdf").write_bytes(b"%PDF-1.7 CV de Jeanne Dupont")
    letter = data / "applications" / str(applai.application_id) / LETTER_PDF
    letter.parent.mkdir(parents=True)
    letter.write_bytes(b"%PDF-1.7 Lettre de Jeanne Dupont")
    files = [file_path(data, applai.application_id, slot, "fr") for slot in (CV, "cover_letter")]
    run = tmp_path / "run"
    agent = Agent(run, applai, uploads=[f for f in files if f is not None])
    agent.open_tab()
    uploads = run / WORKDIR / UPLOADS
    cv, served_letter = uploads / CV_NAME, uploads / LETTER_NAME

    assert cv.read_bytes() == b"%PDF-1.7 CV de Jeanne Dupont"
    assert served_letter.read_bytes() == letter.read_bytes()
    # The CLI's working directory holds the copies alone, under uploads/.
    assert [f.name for f in (run / WORKDIR).iterdir()] == [UPLOADS]
    assert sorted(f.name for f in uploads.iterdir()) == [CV_NAME, LETTER_NAME]
    assert allowed(agent.call("file_upload", upload(str(cv), str(served_letter))))
    assert allowed(agent.call("file_upload", upload(str(cv))))
    for tool_input in (
        upload(str(data / "cv" / "jeanne-dupont.pdf")),  # the original, outside the run
        upload(str(cv), str(data / "profile.yaml")),
        upload(str(uploads / ".." / UPLOADS / CV_NAME)),
        upload(str(run / CV_NAME)),
        upload(str(run / WORKDIR / CV_NAME)),
        upload(str(run / "chrome-hook-state.json")),
        upload(str(run / "chrome-settings.json")),
        upload(),
        {"paths": str(cv), "tabId": AGENT_TAB},
        {"ref": "ref_42", "tabId": AGENT_TAB},
    ):
        refused = agent.call("file_upload", tool_input)
        assert not allowed(refused), tool_input
        assert CV_NAME in refused.stderr
    image = {"imageId": "ss_4821tq", "ref": "ref_42", "filename": CV_NAME, "tabId": AGENT_TAB}
    assert not allowed(agent.call("upload_image", image))  # no paths: unreadable, refused
    assert not allowed(agent.call("file_upload", upload(str(cv)) | {"tabId": OTHER_TAB}))


def test_a_run_given_no_upload_paths_refuses_every_upload(agent: Agent) -> None:
    agent.open_tab()

    refused = agent.call("file_upload", upload(str(agent.state_path)))

    assert not allowed(refused)
    assert "no file" in refused.stderr


JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00 page du formulaire rempli \xff\xd9"


def test_the_screenshots_taken_in_the_agents_tab_are_kept_in_the_runs_directory(
    agent: Agent,
) -> None:
    assert agent.hook("PostToolUse", CHROME + "computer") is not None
    agent.open_tab()
    run = agent.state_path.parent

    assert allowed(agent.call("computer", SCREENSHOT, response=screenshot(JPEG)))
    shown = {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                          "data": base64.b64encode(PNG).decode()}}  # fmt: skip
    assert allowed(agent.call("computer", SCREENSHOT, response={"content": [shown]}))

    kept = sorted(run.glob("screenshot-*"))
    assert [p.name for p in kept] == ["screenshot-0001.jpeg", "screenshot-0002.png"]
    assert [p.read_bytes() for p in kept] == [JPEG, PNG]


def test_a_screenshot_in_another_tab_or_not_a_screenshot_writes_nothing(agent: Agent) -> None:
    agent.open_tab()
    run = agent.state_path.parent

    for tool_input, response in (
        ({"action": "screenshot", "tabId": OTHER_TAB}, screenshot(JPEG)),
        ({"action": "zoom", "region": [0, 0, 400, 300], "tabId": AGENT_TAB}, screenshot(JPEG)),
        (SCREENSHOT, screenshot(b"<html>pas une image</html>")),
        (SCREENSHOT, screenshot(PNG, "image/jpeg")),
        (SCREENSHOT, [{"type": "image", "data": "%%% pas du base64", "mimeType": "image/png"}]),
        (SCREENSHOT, [{"type": "text", "text": "Screenshot failed"}]),
    ):
        payload = {"tool_input": tool_input, "tool_response": response}
        after = agent.run("PostToolUse", CHROME + "computer", payload)
        assert after.returncode == 0, after.stderr

    assert list(run.glob("screenshot-*")) == []
