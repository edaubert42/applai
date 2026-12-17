# A stage is handed what follows it

The stages import each other in one direction (#975), except where a lower stage reached up: to start what comes next, or to plumbing that sat too high. Drafting imported copilot's and fast apply's answers gates and the fill plan; each such import made the order a guess and the layers a list of exceptions.

- **The rule.** A stage imports no stage above it. What follows a stage is handed to it by its caller.
- **One package names the order.** `applai/pipeline/` sits above the stages and below `control`: it is the only place that says what runs after what. The API, the supervisor and the demo start a stage through it.
- **A gate runs in the stage's last transaction.** It is handed in as a callable that receives the open session and runs in the transaction of the move it follows, as before (ADR 0004, 0012, 0014). A gate that does not pass leaves the application where the stage put it; a gate that raises rolls the move back and is kept as the stage's error, for a retry.
- **Nothing handed in, nothing follows.** A stage called alone moves the application and starts nothing.
- **Below the pipeline, the caller hands it on.** A stage that starts another (the form reader, Review on a letter page) receives the entry to start from its own caller; routes in `form/` read it from the app's state, set by `app.py`.
- **Shared codes move down.** A value two stages read sits below both: the supervisor's `blocked` and `handed_over` now live with `Supervision`.

## Considered options

- **Keep the local imports.** Rejected: each is an exception to the layers, and a new one goes unnoticed until a cycle breaks the import.
- **A registry stages look up at run time.** Rejected: what follows a stage would be hidden in a global, read nowhere near the call.

## Consequences

- Drafting is applied here (#984); Review's gate (#995), the scan (#996), Notion (#997) and the Chrome hook (#998) follow the same rule.
- What a gate checks does not change.
