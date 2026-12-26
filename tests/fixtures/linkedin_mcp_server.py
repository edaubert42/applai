"""A fictional LinkedIn MCP server over stdio, for tests: python THIS_FILE JOBS CALLS [STARTS].

JOBS is a JSON file mapping a job id to what get_job_details returns; an id it lacks makes
the tool fail, and {"_error_code": code} makes it fail with that code in its _meta, as the real
server does since 4.30.0 (once the file "_until" exists, when given). The id "search" holds what
search_jobs returns.
Every tool call is appended to CALLS, one JSON line each, before it runs.
Each start appends the server's process id to STARTS, when given, one line each.
Like the candidate's real server, it also has a tool that acts on LinkedIn.

Uses only the standard library for the stdio JSON-RPC framing so starting dozens of test
subprocesses does not pay `mcp` / `pydantic` / `uvicorn` import time on every spawn.
"""

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, cast

jobs_file, calls_file = Path(sys.argv[1]), Path(sys.argv[2])
starts_file = Path(sys.argv[3]) if len(sys.argv) > 3 else None


def _record(tool: str, arguments: dict[str, Any]) -> None:
    with calls_file.open("a") as calls:
        calls.write(json.dumps({"tool": tool, "arguments": arguments}) + "\n")


def _call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "connect_with_person":
        _record("connect_with_person", {"profile_url": arguments.get("profile_url", "")})
        return {"content": [{"type": "text", "text": "connection request sent"}], "isError": False}
    if name not in ("get_job_details", "search_jobs"):
        return {"content": [{"type": "text", "text": f"unknown tool {name}"}], "isError": True}
    job_id = str(arguments["job_id"]) if name == "get_job_details" else "search"
    _record(name, arguments)
    jobs: dict[str, Any] = json.loads(jobs_file.read_text())
    if job_id not in jobs:
        return {"content": [{"type": "text", "text": f"no job {job_id}"}], "isError": True}
    payload: Any = jobs[job_id]
    if isinstance(payload, dict) and "_error_code" in payload:
        failure = cast(dict[str, Any], payload)
        while "_until" in failure and not Path(failure["_until"]).exists():
            time.sleep(0.01)
        meta = {"linkedin.dev/error": {"code": failure["_error_code"]}}
        return {"content": [{"type": "text", "text": "failed"}], "isError": True, "_meta": meta}
    if isinstance(payload, dict) and "_extra_blocks" in payload:
        raw = cast(dict[str, Any], payload)
        job = {k: v for k, v in raw.items() if k != "_extra_blocks"}
        extras = cast(list[str], raw["_extra_blocks"])
        blocks = [
            {"type": "text", "text": json.dumps(job)},
            *({"type": "text", "text": text} for text in extras),
        ]
        return {"content": blocks, "isError": False}
    text = payload if isinstance(payload, str) else json.dumps(payload)
    return {"content": [{"type": "text", "text": text}], "isError": False}


def _reply(message_id: Any, result: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message_id, "result": result}) + "\n")
    sys.stdout.flush()


def _serve() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message: dict[str, Any] = json.loads(line)
        if "id" not in message:
            continue  # notification
        msg_id = message["id"]
        method = message.get("method")
        params: dict[str, Any] = message.get("params") or {}
        if method == "initialize":
            _reply(
                msg_id,
                {
                    "protocolVersion": params.get("protocolVersion", "2024-11-05"),
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fictional-linkedin", "version": "1.0"},
                },
            )
        elif method == "tools/list":
            _reply(
                msg_id,
                {
                    "tools": [
                        {"name": "get_job_details", "inputSchema": {"type": "object"}},
                        {"name": "search_jobs", "inputSchema": {"type": "object"}},
                        {"name": "connect_with_person", "inputSchema": {"type": "object"}},
                    ]
                },
            )
        elif method == "tools/call":
            _reply(msg_id, _call_tool(str(params["name"]), dict(params.get("arguments") or {})))
        else:
            _reply(msg_id, {})


if __name__ == "__main__":
    if starts_file:
        with starts_file.open("a") as starts:
            starts.write(f"{os.getpid()}\n")
    _serve()
