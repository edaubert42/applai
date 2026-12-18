# A Workday form's steps are filled by code; the agent only fills what is left

On a Workday form, the form_reader stops on « My Information »: a Workday step cannot be turned without filling it. The form_filler fills that step in about 75 s, and the candidate fills « My Experience », the application questions and « Voluntary Disclosures » field by field: about an hour per application, with a session that expires and loses an unsaved step. Every Workday site draws the same standard steps with the same `data-automation-id`s, and their values already exist in `workday.yaml` and the CV source. So for Workday only, code fills the steps and the agent fills what code leaves (owner, #1031, 18 Dec 2026). This amends ADR 0013:

- **applAI plans each step.** From the fields the extension reads on the step (`readForm`), applAI plans the fill as `plan_fill` does today: the profile, `workday.yaml`, the CV source and the checked answers.
- **The extension carries out the plan.** In the locked tab, it fills each field by its `data-automation-id`, reads the values back, and clicks « Save and Continue » after each step, so a saved step survives an expired session.
- **The site's own questions go through the gates.** The fill stops on the first step holding the site's own questions (drafted fields): the form_reader reads it, Drafting drafts it, the candidate checks it at the answers gate, then the fill goes on.
- **It stops on « Review ».** The fill never clicks « Submit »; the submit lock is unchanged (ADR 0003, 0011), and so are the send authorization, fast apply and autosend (ADR 0004, 0012).
- **The agent fills only what is left.** A field the code cannot fill (an option it cannot match, a widget it does not know) is left to the form_filler, then to Review's problems; it is never filled with a near value.
- Every other site is unchanged: the agents read and fill it (ADR 0013).

## Considered options

- **The form_filler turns each step itself.** No new ADR, but minutes and a model call per step, and a session that expires between steps. Rejected.

## Consequences

- A Workday application reaches « Review » in a few minutes, each step saved, with model calls only for the site's own questions (the form_reader and Drafting) and for the fields the code leaves (the form_filler).
- There is no end-to-end test in CI: a real Workday form, behind the candidate's sign-in, cannot run there. The step code is tested on its own, as the hook, the submit lock and the confirmation watch are (ADR 0013), and a change on Workday's side shows on a real application, not in CI.
- Workday may change its `data-automation-id`s. A changed id leaves its field to the form_filler, then to Review's problems, never to a wrong value; the code is fixed in its own issue.
- This brings back hand-written filling, which ADR 0013 removed, for one ATS: its widgets and steps are maintained by hand.
- The code follows in its own issues: filling text, dropdowns, choices, dates and files (#1033), search lists and add-another sections (#1034), planning one step at a time (#1035), the step loop up to « Review » (#1036).
