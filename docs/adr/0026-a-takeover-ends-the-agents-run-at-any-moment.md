# A takeover ends the agent's run, at any moment

ADR 0023 let the candidate take over only a form filled and reviewed, with no agent at work: before that they were stuck, their clicks cancelled, with no way out but another tab. The owner's rule (28 December 2026): the candidate can always go on. This amends ADR 0023. ADR 0003 is unchanged: a takeover sends nothing and authorizes nothing, and no agent has a tool that reaches it.

- **`Take over` is offered in every tab the lock holds**, whatever the state: a copilot tab an agent works in, an agent's own tab, the tab the form was read in, which stays locked (`read_tab`). Not once the application is validated (applAI may be about to send it), sent, refused or dropped.
- **The runs end first.** Every agent on the application is told to end, and none starts meanwhile; only once all are over is the tab freed. The CLI gets a SIGTERM, then a SIGKILL 3 s later. Not over in 10 s: nothing is freed, the panel says so, and the next try goes on from there. A tab is never both free and driven.
- **A run ended is `stopped`, not a failure**: its late answer writes nothing, its error is cleared. A Review ended is `review_stopped`; the candidate may run it again.
- **What the agents filled stays in the page**, and the state stays. In a tab the form filled last is not in (read again there, or a fill again under way), the application goes back to `drafted`, its fill forgotten: the send has nothing to be compared with.
- **Nothing starts by itself afterwards**, code's own fill included, and the answers gate is refused: nothing would plan the fill. Before the form is filled, a new click on the offer, once that tab is closed, starts it again, a CV tailoring the takeover ended included.
- **A click cancelled in a locked tab says why**, once a page, and names `Take over`. A script's says nothing; an agent's own click, as trusted as the candidate's, may.

## Considered options

- **Free the tab at once, and let the hook refuse the agent's next call.** Rejected: a call already sent still acts.
- **Leave Drafting go on.** Rejected: it would plan a fill and start the form_filler.

## Consequences

- A takeover waits for any stage that holds the application, a CV being rendered too, and may ask for a second try.
