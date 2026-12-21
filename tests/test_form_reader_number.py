"""Form capture: a text input that only takes a number is read as a field of type number."""

from pathlib import Path

import pytest
from chrome_reading import (
    NAME,
    Chrome,
    Field,
    add_application,
    chrome_app,
    form_read,
    get_application,
    read_now,
)
from fastapi.testclient import TestClient
from sqlalchemy import Engine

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
    application_id = add_application(engine)
    backend = Chrome(form_read(NAME, SALARY))

    with TestClient(chrome_app(tmp_path, backend), base_url="http://127.0.0.1") as client:
        read_now(client, application_id)

    application = get_application(engine, application_id)
    assert (application.state, application.form_fields) == ("form_captured", [NAME, SALARY])
    for schema in (form_reader.SCHEMA, FIELDS_SCHEMA):
        assert "number" in schema["properties"]["fields"]["items"]["properties"]["type"]["enum"]
    prompt = " ".join(form_reader.SYSTEM_PROMPT.split())
    assert '"number" for a text input that only takes a number (<input type="number">)' in prompt
