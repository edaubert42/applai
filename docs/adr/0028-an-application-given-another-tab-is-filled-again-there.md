# An application given another tab goes on from its step there, everything filled again

An unfinished application often has no tab left: the candidate closed it, or the agents prepared it with none. The click took it over, but what the old tab held still counted, so the new page stayed partly empty. The owner decided on 30 December 2026 that an unfinished application is always resumed in the browser, on copilot (#1533). This amends ADR 0014, 0020 and 0023; ADR 0003 is unchanged: a new tab sends nothing and authorizes nothing.

- **A tab other than the application's is a new page, so an empty one.** The state says where to go on, never what the page holds: below `filled`, code fills again each field of a form it read, and the form_filler the others.
- **A filled form is filled again**, whether or not the old tab was reported closed, with the candidate's saved edits. A reviewed or checked one goes back to `filled`, the candidate's move.
- **Once per tab, no longer once per application**: the form's URL step and the Google click (ADR 0020).
- **The answers gate passes** with actor `copilot`, and fast apply ends (`taken_over`): the send is the candidate's click.
- **One question outlives the old tab**: a send left unconfirmed is still asked about.
- **Refused, nothing written**: while the form_filler works on it in another tab, and once validated, as applAI may be about to send it.
- **The same tab given again changes nothing**; only a step that failed starts again.

**By hand holds until the candidate resumes the application** (#1538). The ask alone changes nothing; once its tab is given, the application is copilot's for good, its tab closed or not, and its URL added again is refused. Its texts are kept word for word. The letter goes in the form's letter slot, on each page that has one, and an answer in the only field with its label. A text no field takes stays stored, shown nowhere, and is never cut. Its checked CV gives its title, contract and photo to the one sent, even over one tailored before, and no other is tailored. The click on the offer still refuses an application by hand.

## Considered options

- **Keep what code reported in the old tab.** Rejected: those fields are empty in the new page.
- **Have code refill a Workday form past its first page.** Not built: the new tab opens on the first page, and code fills only a form's last one. The form_filler is given the whole form.

## Consequences

- A click in another tab while the filled one is still open fills a second copy of the form. The old tab's reports are refused.
