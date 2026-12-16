"""A mail confirming an application, or a sure refusal of one, goes to the candidate's Outlook
folder of job updates (#880, #967), against a fake Graph and model, on a real database."""

import threading
import time
from datetime import timedelta
from pathlib import Path

import httpx2
import pytest
from sqlalchemy import Engine
from test_acknowledgment_mail import (  # type: ignore[import-not-found]
    STORED,
    _ack,  # pyright: ignore[reportPrivateUsage]
)
from test_mail import (  # type: ignore[import-not-found]
    ACCESS_TOKEN,
    FakeMicrosoft,
    _signed_in,  # pyright: ignore[reportPrivateUsage]
)
from test_mail import engine as engine  # type: ignore[import-not-found]  # fixture
from test_mail import microsoft as microsoft  # type: ignore[import-not-found]  # fixture
from test_notion import (  # type: ignore[import-not-found]
    NOTION_YAML,
    TOKEN,
    FakeNotion,
    _row,  # pyright: ignore[reportPrivateUsage]
)
from test_notion import notion as notion  # type: ignore[import-not-found]  # fixture
from test_refusal_mail import (  # type: ignore[import-not-found]
    ACKNOWLEDGMENT,
    INTERVIEW,
    RECEIVED,
    REFUSAL,
    _answer,  # pyright: ignore[reportPrivateUsage]
    _app,  # pyright: ignore[reportPrivateUsage]
    _changes,  # pyright: ignore[reportPrivateUsage]
    _mail,  # pyright: ignore[reportPrivateUsage]
    _mails_read,  # pyright: ignore[reportPrivateUsage]
    _read,  # pyright: ignore[reportPrivateUsage]
    _sent,  # pyright: ignore[reportPrivateUsage]
)

import applai.watch.mail
import applai.watch.replies
from applai.agents import AgentResult, FakeBackend
from applai.settings import SettingsError
from applai.watch.mail import GRAPH, SCOPES

FOLDER, FOLDER_ID = "Suivi candidatures", "job-updates-id"
README = (Path(__file__).resolve().parents[1] / "README.md").read_text(encoding="utf-8")


def _settings(tmp_path: Path, folder: str = FOLDER) -> None:
    (tmp_path / "settings.yaml").write_text(f"updates_folder: {folder}\n", encoding="utf-8")


def _with_folder(tmp_path: Path, microsoft: FakeMicrosoft) -> None:
    _settings(tmp_path)
    microsoft.folders[FOLDER] = FOLDER_ID


def _only_moves(microsoft: FakeMicrosoft) -> bool:
    """Every write the mailbox got is a move of reply-1."""
    return all(write == ("POST", "/v1.0/me/messages/reply-1/move") for write in microsoft.writes)


def test_a_sure_acknowledgment_of_a_sent_application_moves_to_the_folder_and_is_recorded(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))

    assert _read(engine, tmp_path, microsoft, FakeBackend([_ack([app_id])])) == []

    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert _app(engine, app_id).acknowledged_at == STORED
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_an_acknowledgment_of_a_validated_application_moves_and_a_second_keeps_the_first_date(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _sent(engine, "Brindille", "Data Engineer", state="validated")
    later = _mail(ACKNOWLEDGMENT, "reply-2")
    later.received = RECEIVED + timedelta(minutes=30)
    microsoft.mails += [_mail(ACKNOWLEDGMENT), later]

    assert _read(engine, tmp_path, microsoft, FakeBackend([_ack([app_id])] * 2)) == []

    assert microsoft.moves == [("reply-1", FOLDER_ID), ("reply-2", FOLDER_ID)]
    application = _app(engine, app_id)
    assert (application.state, application.acknowledged_at) == ("validated", STORED)


def test_a_sure_refusal_of_a_sent_application_moves_to_the_folder_refuses_it_and_is_recorded(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))

    assert _read(engine, tmp_path, microsoft, FakeBackend([_answer("refusal", [app_id])])) == []

    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert _app(engine, app_id).state == "refused"
    assert _changes(engine, app_id) == [("sent", "refused", "watch")]
    assert _mails_read(engine) == [("reply-1", "reply")]


@pytest.mark.parametrize(
    "mail",
    ["doubtful refusal", "refusal of two", "refusal of a validated application", "interview",
     "doubtful acknowledgment", "acknowledgment of two", "no company"],
)  # fmt: skip
def test_no_other_mail_moves(tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, mail: str):
    _with_folder(tmp_path, microsoft)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    other = _sent(engine, "Brindille", "Analytics Engineer")
    validated = _sent(engine, "Brindille", "Data Scientist", state="validated")
    answers: dict[str, tuple[str, AgentResult | None]] = {
        "doubtful refusal": (REFUSAL, _answer("refusal", [app_id], sure=False)),
        "refusal of two": (REFUSAL, _answer("refusal", [app_id, other])),
        "refusal of a validated application": (REFUSAL, _answer("refusal", [validated])),
        "interview": (INTERVIEW + " Brindille", _answer("other", [])),
        "doubtful acknowledgment": (ACKNOWLEDGMENT, _ack([app_id], sure=False)),
        "acknowledgment of two": (ACKNOWLEDGMENT, _ack([app_id, other])),
        "no company": ("Les soldes d'hiver commencent : -30 % sur tout le rayon.", None),
    }
    text, result = answers[mail]
    microsoft.mails.append(_mail(text))
    backend = FakeBackend([result] if result else [])

    assert _read(engine, tmp_path, microsoft, backend) == []

    assert microsoft.moves == [] and microsoft.writes == []
    assert len(backend.specs) == (0 if result is None else 1)
    assert _mails_read(engine) == [("reply-1", "reply")]


def test_without_a_folder_set_an_acknowledgment_is_recorded_and_nothing_is_looked_up_or_moved(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    microsoft.folders[FOLDER] = FOLDER_ID  # in the mailbox, but not in settings.yaml
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))

    assert _read(engine, tmp_path, microsoft, FakeBackend([_ack([app_id])])) == []

    assert _app(engine, app_id).acknowledged_at == STORED
    assert (microsoft.folder_lookups, microsoft.writes) == (0, [])


def test_a_folder_missing_from_the_mailbox_leaves_the_mail_unread_until_it_exists(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _settings(tmp_path)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([_ack([app_id])] * 2)

    errors = _read(engine, tmp_path, microsoft, backend)

    assert errors == [f"talents@example.org: Outlook has no folder « {FOLDER} »"]
    assert _mails_read(engine) == [] and _app(engine, app_id).acknowledged_at is None
    assert microsoft.writes == []

    microsoft.folders[FOLDER] = FOLDER_ID
    assert _read(engine, tmp_path, microsoft, backend) == []
    assert _read(engine, tmp_path, microsoft, backend) == []

    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert _mails_read(engine) == [("reply-1", "reply")]
    assert _app(engine, app_id).acknowledged_at == STORED
    assert len(backend.specs) == 2


def test_a_failed_move_leaves_the_mail_unread_and_a_retry_moves_and_records_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    microsoft.move_failures += [503, httpx2.ConnectError("connection reset by peer")]
    backend = FakeBackend([_ack([app_id])] * 3)

    for _ in range(2):  # HTTP 503, then a network error
        errors = _read(engine, tmp_path, microsoft, backend)

        assert len(errors) == 1 and errors[0].startswith("talents@example.org: ")
        assert FOLDER in errors[0]
        for secret in (ACCESS_TOKEN, "graph.microsoft.com", "reply-1"):
            assert secret not in errors[0]
        assert _mails_read(engine) == [] and _app(engine, app_id).acknowledged_at is None
        assert microsoft.moves == []

    assert _read(engine, tmp_path, microsoft, backend) == []
    assert _read(engine, tmp_path, microsoft, backend) == []

    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert _mails_read(engine) == [("reply-1", "reply")]
    assert _app(engine, app_id).acknowledged_at == STORED
    assert len(microsoft.writes) == 3 and _only_moves(microsoft)


def test_two_overlapping_runs_record_an_acknowledgment_once_and_only_move_it(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    hold = threading.Event()
    backend = FakeBackend([_ack([app_id])] * 2, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(target=lambda: errors.append(_read(engine, tmp_path, microsoft, backend)))
        for _ in range(2)
    ]
    for run in runs:
        run.start()
    for _ in range(200):  # both runs wait for the model, neither has moved nor written
        if len(backend.specs) == 2:
            break
        time.sleep(0.05)
    hold.set()
    for run in runs:
        run.join(30)

    assert errors == [[], []]
    assert _mails_read(engine) == [("reply-1", "reply")]
    assert _app(engine, app_id).acknowledged_at == STORED
    assert microsoft.moves and set(microsoft.moves) == {("reply-1", FOLDER_ID)}
    assert _only_moves(microsoft)


def _notion_row(
    tmp_path: Path, notion: FakeNotion, monkeypatch: pytest.MonkeyPatch, url: str
) -> None:
    """The ledger holds a row of the application, as the old workflow wrote it."""
    (tmp_path / "notion.yaml").write_text(NOTION_YAML, encoding="utf-8")
    monkeypatch.setenv("APPLAI_NOTION_TOKEN", TOKEN)
    monkeypatch.setattr("applai.watch.notion.NOTION_API", notion.url)
    notion.rows = [_row(url, "Data Engineer", "Brindille", "Candidature envoyée")]


def test_a_refusal_whose_folder_is_missing_or_move_fails_stays_unread_and_a_retry_refuses_it_once(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, notion: FakeNotion,
    monkeypatch: pytest.MonkeyPatch,
):  # fmt: skip
    _settings(tmp_path)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    _notion_row(tmp_path, notion, monkeypatch, "https://jobs.example.org/Brindille/Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    microsoft.move_failures += [503, httpx2.ConnectError("connection reset by peer")]
    backend = FakeBackend([_answer("refusal", [app_id])] * 4)

    errors = _read(engine, tmp_path, microsoft, backend)  # the folder does not exist yet

    assert errors == [f"talents@example.org: Outlook has no folder « {FOLDER} »"]
    microsoft.folders[FOLDER] = FOLDER_ID
    for _ in range(2):  # HTTP 503, then a network error
        errors = _read(engine, tmp_path, microsoft, backend)

        assert len(errors) == 1 and errors[0].startswith("talents@example.org: ")
        assert FOLDER in errors[0]
        for secret in (ACCESS_TOKEN, "graph.microsoft.com", "reply-1"):
            assert secret not in errors[0]
    assert _mails_read(engine) == [] and _app(engine, app_id).state == "sent"
    assert _changes(engine, app_id) == [] and microsoft.moves == [] and notion.methods == []

    assert _read(engine, tmp_path, microsoft, backend) == []
    assert _read(engine, tmp_path, microsoft, backend) == []

    assert microsoft.moves == [("reply-1", FOLDER_ID)]
    assert _mails_read(engine) == [("reply-1", "reply")]
    assert _changes(engine, app_id) == [("sent", "refused", "watch")]
    assert notion.methods == ["POST", "PATCH"]  # one query, one write
    assert notion.rows[0]["properties"]["Statut"]["status"]["name"] == "Refus"
    assert len(microsoft.writes) == 3 and _only_moves(microsoft)


def test_two_overlapping_runs_record_a_refusal_once_and_only_move_it(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    _with_folder(tmp_path, microsoft)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    hold = threading.Event()
    backend = FakeBackend([_answer("refusal", [app_id])] * 2, hold=hold)
    errors: list[list[str]] = []
    runs = [
        threading.Thread(target=lambda: errors.append(_read(engine, tmp_path, microsoft, backend)))
        for _ in range(2)
    ]
    for run in runs:
        run.start()
    for _ in range(200):  # both runs wait for the model, neither has moved nor written
        if len(backend.specs) == 2:
            break
        time.sleep(0.05)
    hold.set()
    for run in runs:
        run.join(30)

    assert errors == [[], []]
    assert _mails_read(engine) == [("reply-1", "reply")]
    assert _changes(engine, app_id) == [("sent", "refused", "watch")]
    assert microsoft.moves and set(microsoft.moves) == {("reply-1", FOLDER_ID)}
    assert _only_moves(microsoft)


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("DELETE", "/me/messages/reply-1", None),
        ("POST", "/me/sendMail", {"message": {"subject": "Relance"}}),
        ("POST", "/me/messages/reply-1/forward", {"comment": ""}),
        ("PATCH", "/me/messages/reply-1", {"flag": {"flagStatus": "flagged"}}),
        ("POST", "/me/messages/reply-1/move", {"destinationId": "archive-id"}),
    ],
)
def test_the_fake_mailbox_refuses_any_write_but_a_move_to_the_folder(
    microsoft: FakeMicrosoft, method: str, path: str, body: dict[str, object] | None
):
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    microsoft.folders[FOLDER] = FOLDER_ID
    headers = {"Authorization": f"Bearer {ACCESS_TOKEN}", "Prefer": 'IdType="ImmutableId"'}

    response = microsoft.client.request(method, f"{GRAPH}{path}", json=body, headers=headers)

    assert response.status_code == 405
    assert microsoft.forbidden == [f"{method} /v1.0{path}"]  # the fixture fails the test on it
    microsoft.forbidden.clear()


def test_applai_asks_to_move_mail_and_says_it_moves_acknowledgments_and_sure_refusals_only(
    tmp_path: Path, microsoft: FakeMicrosoft
):
    assert SCOPES == ["Mail.ReadWrite"]
    _signed_in(tmp_path, microsoft)
    assert "Mail.ReadWrite" in microsoft.scopes_asked[0].split()

    login = next(line for line in README.splitlines() if "`applai mail login`" in line)
    for text in (applai.watch.mail.__doc__, applai.watch.replies.__doc__, login):
        assert text is not None
        assert "moves acknowledgments and sure refusals" in text and "nothing else" in text
    assert "Microsoft Graph with read-only access" not in README
    assert "Mail.Read only" not in str(applai.watch.mail.__doc__)


@pytest.mark.parametrize("value", ['""', "12", "[Suivi]"])
def test_a_folder_setting_that_is_not_a_name_stops_the_reading_before_any_mail(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft, value: str
):
    _settings(tmp_path, value)
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(ACKNOWLEDGMENT))
    backend = FakeBackend([_ack([app_id])])

    with pytest.raises(SettingsError, match="updates_folder must be a folder name"):
        _read(engine, tmp_path, microsoft, backend)

    assert _mails_read(engine) == [] and backend.specs == [] and microsoft.writes == []


def test_the_old_name_of_the_setting_stops_the_reading_before_any_mail_and_names_the_new_one(
    tmp_path: Path, engine: Engine, microsoft: FakeMicrosoft
):
    (tmp_path / "settings.yaml").write_text(f"acknowledgment_folder: {FOLDER}\n", encoding="utf-8")
    app_id = _sent(engine, "Brindille", "Data Engineer")
    microsoft.mails.append(_mail(REFUSAL))
    backend = FakeBackend([_answer("refusal", [app_id])])

    with pytest.raises(SettingsError, match="updates_folder"):
        _read(engine, tmp_path, microsoft, backend)

    assert _mails_read(engine) == [] and backend.specs == [] and microsoft.writes == []
    assert _app(engine, app_id).state == "sent"
