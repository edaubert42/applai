# An agent fills the forms the extension cannot, through Claude in Chrome, held to one tab by code

The extension's form capture and filling are written by hand, widget by widget. On a run over five real offers in December 2026, none reached drafting: a Greenhouse search-select ignores synthetic events and froze the extension, an ATS on its employer's own domain was refused, LinkedIn Easy Apply has no form URL. An agent that sees the page handles all of these; the candidate applied that way before applAI. ADR 0005 rejected Claude in Chrome because blocking submission would become an instruction instead of code. Here the refusal stays code, in the page; this amends ADR 0003 and ADR 0005:

- When the extension cannot capture or fill a form, applAI runs one filling agent per application (`claude -p --chrome`) with the form's URL (for LinkedIn Easy Apply, the offer's page), the validated answers and the attachments. Several run at once, each in its own tab group; a setting caps the applications waiting for final validation.
- A Claude Code hook given to every filling agent lets it open one tab and refuses any browser call on another tab, or any navigation off the form's site (without a form URL, the offer page's site, where its « Postuler » is: amended by #548). Checked on the real Claude in Chrome: a call on a second tab was refused before it ran.
- The extension blocks submission in every filling agent's tab until the candidate's final validation of that application: in the page, in the capture phase, before the site's handlers, it cancels every `submit` event and every click or Enter on a send control. This is the code refusal of the submit click that ADR 0003 asks of the filling tools. The lock cannot tell the candidate's click from the agent's, so it lets through only what opens the form and never sends: on LinkedIn, a control in no form whose only send words are « Postuler » or « Apply » (it opens Easy Apply's dialog); and a plain link (`a[href]`, no role) in no form, to another page, from a page on the application's allowed hosts to them, the hosts its hook is held to (#920). Every submit stays cancelled, a sign-in form's included: the candidate signs in in another tab. The agent has no tool that sends. Sending stays applAI's, after a send authorization or under autosend (ADR 0003, 0004).
- The filled tab stays open; the agent reports the filled fields and a screenshot; final validation is unchanged.
- The hand-written path stays first: it is free, fast, and tested in CI. Amended by [ADR 0013](0013-agents-read-and-fill-every-form.md): the agents read and fill every form, and the hand-written path is removed. Amended by [ADR 0014](0014-copilot-fills-the-candidates-tab.md): with copilot, the agents fill the candidate's own tab, and the lock lets the candidate's send through once the form is filled, with no final validation in applAI.

## Considered options

- **Hand-written filling only.** Rejected: every new widget breaks it.
- **The applAI extension runs the agent's actions.** Safest and ready for the cloud, but larger, and trusted clicks need Chrome's `debugger` permission. Kept for when applAI serves other candidates; the agent's tools stay the same.
- **Claude in Chrome without the hook.** Rejected: an agent was seen acting in a second tab of its group.

## Consequences

- Filling needs Chrome open with Claude in Chrome connected to the candidate's Claude account; a disconnection is shown like any other service failure.
- A site that sends through its own script on a click that is not a send control gets past the lock. ADR 0003 is amended to accept this risk openly: the extension watches each locked tab for a confirmation page (`isConfirmed`); when one shows before final validation, the agent is stopped and the application shows « Envoyée sans validation ». Autosend is unchanged: it opens only with the full-application level (ADR 0004).
- The hook and the submit lock are tested on their own; the real Claude in Chrome cannot run in CI.
