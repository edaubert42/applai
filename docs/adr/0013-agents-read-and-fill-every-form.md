# Agents read and fill every form; the hand-written path is removed

ADR 0011 kept the extension's hand-written form capture and filling first, because they were free, fast and tested in CI, and gave the agents only the forms it could not handle. On 4 December 2026, 4 accepted offers on 4 sites reached no filling, each through a case the hand-written path did not know: a Workable `/j/<id>` overview read as « no field », a site outside the extension's list, a « Postuler » that only scrolls the offer's page. Each costs an issue; an agent that sees the page handles them. That trade no longer holds. This amends ADR 0011:

- The form_reader agent reads every form, and the form_filler agent fills every form, through Claude in Chrome (`claude -p --chrome`), one run per application as in ADR 0011.
- The hand-written path is removed: the extension's form capture, its « Postuler » click, its filling, and the form_capture agent that read fields in a form's text without tools.
- The extension keeps the rest: it fetches offer pages (LinkedIn, JobTeaser, Google Jobs) for the form's URL, locks every agent's tab against sending until final validation, watches each locked tab for a confirmation page, and sends after final validation.
- The hook still holds each agent to its one tab and its form's site (ADR 0011).
- Sending stays a human decision (ADR 0003): no agent has a tool that sends, and the send authorization, fast apply and autosend are unchanged (ADR 0004, 0012).
- Amended by [ADR 0014](0014-copilot-fills-the-candidates-tab.md): with copilot, the extension's lock lets the candidate's send through once the agent has filled the form, and applAI does not send.
- Amended by [ADR 0019](0019-code-fills-what-it-read.md): on copilot, the extension reads the form and fills what it read by code, Workday's pages up to « Review »; the form_reader runs only on a page with no form, and the form_filler fills only what code leaves.

## Considered options

- **Keep the hand-written path first, the agents as fallback (ADR 0011).** Rejected: every case it does not know reaches no filling and costs an issue, and keeping both paths means maintaining two ways to capture and fill.
- **Agents for every form, hand-written path kept as fallback.** Rejected: it would still need fixing and testing for every site and widget it does not know, the cost this decision removes, to cover runs the agent fails for reasons (Claude in Chrome disconnected, a timeout) that the candidate's « Réessayer » already covers.

## Consequences

- Every application costs model calls for form capture and filling, measured at about $0.13 and 54 s per form read and about $0.28 per fill.
- Every application needs Chrome open with Claude in Chrome connected to the candidate's Claude account; a disconnection stops form capture and filling, and is shown like any other service failure.
- Form capture and filling are no longer tested end to end in CI: the hook, the submit lock and the confirmation watch are tested on their own, and the real Claude in Chrome cannot run in CI.
- The code changes (removing the hand-written path, starting the agents on every form) follow in their own issues.
