# An agent fills the forms the extension cannot, through Claude in Chrome, held to one tab by code

The extension's form capture and filling are written by hand, widget by widget. On a run over five real offers in December 2026, none reached drafting: a Greenhouse search-select ignores synthetic events and froze the extension, an ATS on its employer's own domain was refused, LinkedIn Easy Apply has no form URL. An agent that sees the page handles all of these; the candidate applied that way before ApplAI. ADR 0005 rejected Claude in Chrome because blocking submission would become an instruction instead of code. This keeps that rule and amends ADR 0005:

- When the extension cannot capture or fill a form, ApplAI runs one filling agent per application (`claude -p --chrome`) with the form's URL, the validated answers and the attachments. Several run at once, each in its own tab group; a setting caps the applications waiting for final validation.
- A Claude Code hook given to every filling agent lets it open one tab and refuses any browser call on another tab, or any navigation off the form's site. Checked on the real Claude in Chrome: a call on a second tab was refused before it ran.
- The extension blocks submission in every filling agent's tab until the candidate's final validation of that application. The agent has no send step. Sending stays ApplAI's, after a send authorization or under autosend (ADR 0003, 0004).
- The filled tab stays open; the agent reports the filled fields and a screenshot; final validation is unchanged.
- The hand-written path stays first: it is free, fast, and tested in CI.

## Considered options

- **Hand-written filling only.** Rejected: every new widget breaks it.
- **The ApplAI extension runs the agent's actions.** Safest and ready for the cloud, but larger, and trusted clicks need Chrome's `debugger` permission. Kept for when ApplAI serves other candidates; the agent's tools stay the same.
- **Claude in Chrome without the hook.** Rejected: an agent was seen acting in a second tab of its group.

## Consequences

- Filling needs Chrome open with Claude in Chrome connected to the candidate's Claude account; a disconnection is shown like any other service failure.
- The page's submit lock is code, but a site may still send through a script ApplAI does not see: autosend for a form filled this way opens per ATS, from its measured correction rate.
- The hook and the submit lock are tested on their own; the real Claude in Chrome cannot run in CI.
