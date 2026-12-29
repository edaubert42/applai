# Agents run through the Claude CLI first, behind one interface

Agents call `claude -p` on the author's Claude subscription instead of the Anthropic API, so building and using applAI costs nothing per token during the job search. Every agent goes through `run_agent(spec) -> result + usage`; the `ClaudeCLI` backend passes `--tools ""`, `--system-prompt`, `--json-schema`, `--model` and `--output-format json`, and gets tools only from applAI's own MCP server through `--strict-mcp-config`. The CLI's JSON output reports cost at API list price, so cost per application is measured from day one. An `AnthropicAPI` backend replaces it for multi-user, and a `ReplayBackend` serves the demo.

One exception, under [ADR 0011](0011-an-agent-fills-through-claude-in-chrome.md): `run_in_chrome(spec, settings)` gives an agent Claude in Chrome's tools alone (`--chrome --allowedTools "mcp__claude-in-chrome__*"`, `--tools ""` kept), held to one tab by the hook its settings run. A filling agent's run that attaches files gets the built-in `Read` tool alone (`--tools "Read"`, never in `--allowedTools`) and works in a directory of its run that holds only `uploads/`, the copies of those files: Claude in Chrome's file upload sends only files the session may read, which `--tools ""` or `--add-dir` never allowed (#725). The hook still refuses any other path. No spec can ask for it. Amended by [ADR 0027](0027-one-agent-reads-the-web-for-company-facts.md): a second exception, `run_on_web(spec)`, gives the `company_reader` agent WebSearch and WebFetch alone.

## Consequences

- Cost estimates are only comparable to the API if each agent replaces the CLI's default system prompt.
- Subscription rate limits apply; the bench must stay small enough to run on them.
- Connectors reached through the CLI (mailbox, Notion) are tied to the author's account and need their own OAuth before multi-user.
