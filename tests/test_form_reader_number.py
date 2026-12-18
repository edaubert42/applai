"""Form capture: a text input that only takes a number is read as a field of type number."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine
from test_form_reader import (  # type: ignore[import-not-found]
    NAME,
    Chrome,
    Field,
    _app,  # pyright: ignore[reportPrivateUsage]
    _application,  # pyright: ignore[reportPrivateUsage]
    _get,  # pyright: ignore[reportPrivateUsage]
    _read,  # pyright: ignore[reportPrivateUsage]
    _read_now,  # pyright: ignore[reportPrivateUsage]
)

from applai.texts import form_reader
from applai.texts.capture import FIELDS_SCHEMA

SALARY: Field = {
    "label": "What are your salary expectations for this role?",
    "type": "number",
    "required": True,
    "options": [],
}


@pytest.fixture
def engine(scanned_engine: Engine) -> Engine:
    return scanned_engine


def test_a_form_read_with_a_number_input_stores_it_as_a_number_field(
    tmp_path: Path, engine: Engine
):
    application_id = _application(engine)
    backend = Chrome(_read(NAME, SALARY))

    with TestClient(_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        _read_now(client, application_id)

    application = _get(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", [NAME, SALARY])
    for schema in (form_reader.SCHEMA, FIELDS_SCHEMA):
        assert "number" in schema["properties"]["fields"]["items"]["properties"]["type"]["enum"]
    prompt = " ".join(form_reader.SYSTEM_PROMPT.split())
    assert '"number" for a text input that only takes a number (<input type="number">)' in prompt
