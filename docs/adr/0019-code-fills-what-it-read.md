# On copilot, code fills what it read; the agents fill only what is left

Over the 14 days to 18 December 2026, the form_reader took 58 s a run and 37 of 99 runs failed, an application waited 137 s (median) for a filling agent, and the form_filler took 87 s. On Workday it filled only « My Information », and the candidate filled the rest by hand: 27 to 198 min from accept to send, with a session that expires. The values already exist (the profile, `workday.yaml`, the CV source, the checked answers), and the extension already reads any form in the page (`readForm`). So on copilot (ADR 0014), the extension reads and fills the form by code, and the agents only do what code cannot (owner, #1031, 18 Dec 2026). This amends ADR 0013 and 0014:

- **Code reads.** The extension reads the page of the candidate's tab (`readForm`). A read that holds a form is the form capture; the form_reader runs only when it holds none (an offer's page, a « Postuler » to click).
- **Code follows the form's URL step.** A read with no form, whose form is one step away (another page, or a step of the same page such as `#declareStep1`), is answered `follow` once: the extension navigates the locked copilot tab to the form's URL, or to the read's « Postuler » link on the lock's hosts, and reads again; never by a click (#1090). A read after it with no form goes to the form_reader.
- **Code fills what code read.** applAI plans the fill from that read as `plan_fill` does (the profile, `workday.yaml`, the CV source, the checked answers, the files); the extension carries out the actions in the tab, reads the values back and reports which hold. A form the form_reader read is filled by the form_filler, as today: its field indexes are the reader's own.
- **In two rounds.** The fields code knows without a model (identity, links, phone, Workday rows) are filled as soon as the form is read; the answers and the files once Drafting and the plan end. There is no stop at the answers gate (ADR 0014, unchanged): the candidate edits in the page.
- **Nothing blocks.** A field that does not hold its value, or a choice field with no action, goes to the form_filler, which is given only those. This is what differs from the hand-written path ADR 0013 removed, where a widget code did not know stopped the application.
- **Workday.** Code turns its pages (« Save and Continue ») up to « Review ».
- **No send.** Code never clicks a send control, and the submit lock is unchanged (ADR 0003, 0011); so are the send authorization, fast apply and autosend (ADR 0004, 0012).

## Considered options

- **Workday only.** Rejected: Workday made 3 sends of 58 in those 14 days; the other forms wait for agents too.
- **The form_filler turns each Workday page.** Rejected: minutes and a model call per page, and a session that expires between pages.
- **Code fill on the agents' queue path too.** Later: copilot is the fast path, where the candidate waits.

## Consequences

- There is no end-to-end test in CI: a real form, behind the candidate's sign-in, cannot run there (as in ADR 0013).
- A site may change its markup: what no longer holds falls to the form_filler.
- The code follows in its own issues (#1031); sign-in has its own ADR (#1043).
