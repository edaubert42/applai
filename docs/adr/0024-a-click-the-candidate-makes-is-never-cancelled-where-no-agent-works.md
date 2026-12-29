# A click the candidate makes is never cancelled where no agent works

On 28 December 2026, on a site whose form applAI had not read, the lock (ADR 0011) cancelled the candidate's own « Suivant » in their copilot tab, with no message; they applied from another tab, and nothing recorded it. The owner's rule: a click the candidate makes always goes through. The lock is there for agents and code. ADR 0023 found no way to tell the candidate's click from an agent's, as both are trusted events; but in a copilot tab no agent works in, only code acts, and code's clicks are not trusted. This amends ADR 0011, 0014 and 0023. ADR 0003 is unchanged: no agent and no code sends.

- **In a copilot tab no agent works in, a trusted click, press or Enter always passes**, whatever the application's state, while code fills too. So does what it causes: all its handlers do at once, then, for a site that checks or uploads first, a submit or a click in the same form as the button pressed, for a minute at most (5 s for a button that neither sends, submits nor turns the page).
- **A script's click on a send control, or a submit the candidate did not cause, stays cancelled**, just after a click on a field or on another form's button too. A `submit` event's own `isTrusted` proves nothing: a script's is trusted.
- **Where an agent works, or applAI cannot say whether one does, every send is cancelled**, as before. An agent that comes to the tab waits for a lock set anew: one set before it came, or reported by a sync that did not know of it, does not count.
- **What the candidate sends is recorded from any state before `sent`**, with its fields. Before the form is filled a click may only open the form or turn a page, so another address confirms nothing: only the site's words do; else `I sent it` is offered. The answers nobody accepted get no label.
- **A page the candidate turns ends its fill**: code reports nothing of it, and types on the next page none of its actions.

## Considered options

- **Let every click through once applAI has read no form.** Rejected: the candidate may also want to go faster than the fill.
- **Trust a submit's `isTrusted`.** Rejected: it is true for `requestSubmit()`.

## Consequences

- While an agent works in the tab, the candidate's clicks are cancelled: `Take over` is their way out ([ADR 0026](0026-a-takeover-ends-the-agents-run-at-any-moment.md)).
- A site that sends more than a minute after the click, or from another form than the button's, has its send cancelled.
