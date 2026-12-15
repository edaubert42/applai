# Copilot: Review runs on the filled form and warns

Whatever the path, what the candidate sends is reviewed first (owner, 15 Dec 2026). ADR 0014 left copilot with no Review: the candidate checked the filled form in the page alone. This amends ADR 0014: « Review does not run » becomes « Review runs and warns ».

- **Review runs.** After copilot's fill, Review runs on the filled form as on any other application: the fields, the CV's title line with its contract's suffix, the letter. Its problems are stored on the application.
- **It warns.** The extension's window shows « Relecture en cours », then « Relecture : rien à signaler » or each problem with its field, blocking ones first. A failed Review shows there with « Relancer la relecture »; a retry reviews once.
- **It never holds the send back.** The application stays `filled`, and the send stays the candidate's click: Review neither cancels it nor delays it, running or with a blocking problem standing (the 2 s rule of ADR 0014 stands).
- **The trace says it.** An application sent while Review ran, or with a blocking problem standing, says so in its send's label (`review_running`, `review_blocking`), shown in its trace. It stays `sent`: a Review result that comes after the send is stored and never moves the state back.
- **Only the latest fill.** Each stored fill is counted; Review writes its result only while the fill it read is still the form's, so two overlapping fills of the same tab never leave the older fill's result.

## Considered options

- **Cancel the send while Review runs or a blocking problem stands.** Rejected by the owner: warn only. A held send in the candidate's own tab is a stop on the path copilot exists to remove (ADR 0014).
- **Move a copilot application to `reviewed`.** Rejected: the lock and the send path wait for `filled`, and nothing a `reviewed` state gates applies to a send the candidate makes in the page.

## Consequences

- Each copilot application costs one more Sonnet call.
- The send's label holds a reason when the candidate sent before Review's result or over a blocking problem, so the owner can read how often warnings are passed over.
