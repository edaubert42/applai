# The candidate takes over, in its own tab, a form an agent filled

The lock (ADR 0011) cannot tell the candidate's click from the agent's, so in a tab an agent filled it cancels both, with no message, until final validation in applAI. On 22 December 2026 the owner, sending by hand in such a tab, took it for the site's bot blocker. This amends ADR 0011 and ADR 0014: the lock goes off at final validation, or when the candidate takes the tab over from the extension, which an agent cannot click.

- **It becomes a copilot application** on the tab its lock is on: the lock lets the candidate's click through, what they send is read and recorded, and the side panel serves it (ADR 0014, 0016). A reviewed or checked form goes back to `filled`, a move of the candidate's. At the send, an answer already accepted or edited gets a second label only if it was changed in the tab (ADR 0004).
- **It sends nothing and authorizes nothing** (ADR 0003). A takeover and a final validation at the same moment exclude each other: no application is both copilot's and authorized to send. Fast apply ends, with the code `taken_over` (ADR 0012).
- **A problem never holds it back** (owner, 22 Dec 2026). The review is kept and shown, a required field found empty included, and so is a review that failed: the candidate sees the page and decides. A blocking problem goes in the send's label (`review_blocking`).
- **It waits for the agents.** It is refused while an agent works on the form or its review runs, and for any tab but the one the lock is on. A `validated` application is not taken over: its lock is off already, and applAI may be about to send it.
- **No agent starts on it by itself afterwards**: the supervisor leaves it alone, until its answers are reopened. The candidate may still ask for a review or a new fill.

- Amended by [ADR 0024](0024-a-click-the-candidate-makes-is-never-cancelled-where-no-agent-works.md): in a copilot tab no agent works in, a trusted click is the candidate's, and the lock tells it from a script's.
- Amended by [ADR 0026](0026-a-takeover-ends-the-agents-run-at-any-moment.md): it no longer waits for the agents, it ends their run, at any state below `validated`.
- Amended by [ADR 0028](0028-an-application-given-another-tab-is-filled-again-there.md): copilot's click in another tab brings a reviewed or checked form back to `filled` too, and fills it again there.

## Considered options

- **Hold the takeover back on a blocking problem.** Rejected by the owner: a held send is a stop on the way (ADR 0016).
- **Tell the candidate's click from the agent's in the page.** Rejected: both are trusted clicks there.

## Consequences

- Code did not read the form: an answer adjusted after the takeover does not reach the page by itself (`by_code` is false).
- `applications.copilot_taken_over_at` tells a taken over application from one copilot filled, whose failed review the supervisor still retries.
