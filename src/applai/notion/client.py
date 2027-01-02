"""Notion's HTTP API: the one place that knows its URLs, version, timeout and token header.

It imports nothing of applAI. The API version is pinned to 2022-06-28, because databases are
queried by id there, without the data sources of later versions. A request that fails raises
NotionError, whose message names Notion's HTTP status or the kind of answer, never a value of a
row or property (the candidate's data, ADR 0001) and never the token (a secret).

Each function that talks to Notion takes the token and a base_url: None reads NOTION_API.
"""

import http.client
import json
import re
import urllib.error
import urllib.request
import uuid
from datetime import date
from pathlib import Path
from typing import Any, cast

NOTION_API = "https://api.notion.com"
NOTION_VERSION = "2022-06-28"  # databases are queried by id, without data sources
TIMEOUT_SECONDS = 30
_PAGE_ID = re.compile(r"^[0-9A-Za-z_-]+$")


class NotionError(Exception):
    """A sync or write that cannot run. The message never holds a Notion value or token."""


def query(database_id: str, token: str, base_url: str | None = None) -> list[dict[str, Any]]:
    """Every row of the database, in Notion's order, following next_cursor."""
    url = f"{_root(base_url)}/v1/databases/{database_id}/query"
    pages: list[dict[str, Any]] = []
    cursor: str | None = None
    while True:
        body = {"page_size": 100} | ({"start_cursor": cursor} if cursor else {})
        answer = _request("POST", url, token, body, "query")
        pages += answer.get("results", [])
        cursor = answer.get("next_cursor")
        if not answer.get("has_more") or not cursor:
            return pages


def database(database_id: str, token: str, base_url: str | None = None) -> dict[str, Any]:
    return _request("GET", f"{_root(base_url)}/v1/databases/{database_id}", token, None, "query")


def create_page(body: dict[str, Any], token: str, base_url: str | None = None) -> None:
    _request("POST", f"{_root(base_url)}/v1/pages", token, body, "write")


def has_icon(page: dict[str, Any], token: str, base_url: str | None = None) -> bool:
    """Whether the page has an icon now, read again from Notion."""
    pid = _valid_id(page.get("id"), "a page")
    return bool(_request("GET", f"{_root(base_url)}/v1/pages/{pid}", token, None).get("icon"))


def update_page(
    page: dict[str, Any], body: dict[str, Any], token: str, base_url: str | None = None
) -> None:
    """Patch the page, whose id is checked before it goes into the URL."""
    pid = _valid_id(page.get("id"), "a page")
    _request("PATCH", f"{_root(base_url)}/v1/pages/{pid}", token, body, "write")


def upload_file(
    path: Path, content_type: str, token: str, base_url: str | None = None
) -> dict[str, Any]:
    """Upload the file to Notion; the answer is the icon to set a page's with."""
    root = _root(base_url)
    try:
        payload = path.read_bytes()
    except OSError:
        raise NotionError("Notion logo upload failed: cannot read file.") from None
    created = _request(
        "POST",
        f"{root}/v1/file_uploads",
        token,
        {"filename": path.name, "content_type": content_type},
        "logo upload",
    )
    uid = _valid_id(created.get("id"), "a file upload")
    boundary = f"applai-{uuid.uuid4().hex}"
    body = (
        (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{path.name}"\r\n'
            f"Content-Type: {content_type}\r\n\r\n"
        ).encode()
        + payload
        + f"\r\n--{boundary}--\r\n".encode()
    )
    _request_raw(
        "POST",
        f"{root}/v1/file_uploads/{uid}/send",
        token,
        body,
        f"multipart/form-data; boundary={boundary}",
        "logo upload",
    )
    return {"type": "file_upload", "file_upload": {"id": uid}}


def text(page: dict[str, Any], name: str) -> str | None:
    """A property's value as plain text, or None if it is absent, empty or of an unread type."""
    prop = cast(dict[str, Any], page.get("properties") or {}).get(name)
    if not isinstance(prop, dict):
        return None
    fields = cast(dict[str, Any], prop)
    kind = fields.get("type")
    value = fields.get(kind) if isinstance(kind, str) else None
    if isinstance(value, str):  # url, email, phone_number
        plain = value
    elif isinstance(value, list):  # title, rich_text
        plain = "".join(str(part.get("plain_text", "")) for part in cast(list[Any], value))
    elif isinstance(value, dict):  # status, select
        plain = str(cast(dict[str, Any], value).get("name") or "")
    else:
        return None
    return plain.strip() or None


def day(page: dict[str, Any], name: str) -> date | None:
    """A date property's day (its start), as written in Notion; None if absent or empty."""
    prop = cast(dict[str, Any], page.get("properties") or {}).get(name)
    value = cast(dict[str, Any], prop).get("date") if isinstance(prop, dict) else None
    start = cast(dict[str, Any], value).get("start") if isinstance(value, dict) else None
    return date.fromisoformat(str(start)[:10]) if start else None


def status_value(container: dict[str, Any], name: str, status: str) -> dict[str, Any]:
    """A status property's value to write, in the kind (status or select) the container has."""
    kind = "select" if _prop_type(container, name) == "select" else "status"
    return {kind: {"name": status}}


def property_value(database: dict[str, Any], name: str, value: str, default: str) -> dict[str, Any]:
    """A text property's value to write, in the kind the database has (default if unknown)."""
    kind = _prop_type(database, name) or default
    if kind == "url":
        return {"url": value}
    if kind == "select":
        return {"select": {"name": value}}
    key = "title" if kind == "title" else "rich_text"
    return {key: [{"text": {"content": value}}]}


def _root(base_url: str | None) -> str:
    return (base_url or NOTION_API).rstrip("/")


def _valid_id(value: object, what: str) -> str:
    if not isinstance(value, str) or not _PAGE_ID.fullmatch(value):
        raise NotionError(f"Notion answered with {what} without a valid id.")
    return value


def _prop_type(container: dict[str, Any], name: str) -> str | None:
    prop = cast(dict[str, Any], container.get("properties") or {}).get(name)
    ptype = cast(dict[str, Any], prop).get("type") if isinstance(prop, dict) else None
    return ptype if isinstance(ptype, str) else None


def _request(
    method: str, url: str, token: str, body: dict[str, Any] | None, action: str = "request"
) -> dict[str, Any]:
    data = json.dumps(body).encode() if body is not None else None
    ctype = "application/json" if body is not None else None
    return _request_raw(method, url, token, data, ctype, action)


def _request_raw(
    method: str,
    url: str,
    token: str,
    data: bytes | None,
    content_type: str | None,
    action: str = "request",
) -> dict[str, Any]:
    headers = {"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION}
    if content_type is not None:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as response:
            answer = json.load(response)
    except urllib.error.HTTPError as error:
        raise NotionError(f"Notion refused the {action}: HTTP {error.code}.") from None
    except (OSError, http.client.HTTPException) as error:  # a connection dropped midway included
        raise NotionError(f"Notion cannot be reached: {getattr(error, 'reason', error)}.") from None
    except ValueError:
        raise NotionError("Notion answered with something that is not JSON.") from None
    if not isinstance(answer, dict):
        raise NotionError("Notion answered with something that is not a JSON object.")
    return cast(dict[str, Any], answer)
