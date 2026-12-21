"""The reviewed choices of a validation, and the authorization that lets them through."""

from typing import Any

from applai.agents import AgentResult, Usage

REVIEWED = AgentResult(output={"problems": []},
                       usage=Usage(model="claude-sonnet-5-5", duration_ms=1))  # fmt: skip


def authorize(client: Any, application_id: int) -> Any:
    """« Tout est bon, envoyer » on the reviewed form."""
    return client.post(f"/api/applications/{application_id}/validate-and-authorize",
                       json={"state": "reviewed"})  # fmt: skip
