# Copilot: applAI fills the offer the candidate has open, and the candidate sends it

To send about 15 applications a day, the candidate wants a path with no stop between applAI and Chrome: they open an offer, click « Remplir avec applAI » in the extension, edit the filled form in the page and send it themselves. Every stop of the current path (form URL, Correct, Review, final validation in applAI) is a place an application waits or blocks. **Copilot** is that path. It is added beside the others, which stay unchanged. This amends ADR 0003, 0004, 0011 and 0013:

- **Start.** The extension's window shows the offer, the language (French or English, found in the page's text by `offer_language`, changeable) and the photo (Auto, With, Without; Auto applies the profile's rule). « Remplir avec applAI » sends the tab's URL and these choices to applAI.
- **One offer, one application.** An unknown URL becomes an offer with origin `manual`. The click counts as the candidate accepting the offer (a label at the offer level, actor `candidate`), with no triage. An offer already sent, by applAI or in the old workflow's Notion, or whose company has no place left, is refused, and the window names the earlier application. So is one whose form's URL turns out to be another application's (#1456): applAI drops it as a duplicate, before anything is filled. An application still in progress is taken over, never duplicated.
- **The candidate's tab.** The form_reader and the form_filler work in the tab the candidate clicked from, held to it by the hook (ADR 0011). The answers gate is passed with actor `copilot`, with no label; the candidate checks the answers in the page instead. Review does not run. Amended by [ADR 0016](0016-copilot-review-runs-and-warns.md): Review runs on the filled form and warns in the extension's window; it never cancels or delays the candidate's send.
- **Files.** The window lists the files the form_filler attaches (the tailored CV, the letter when asked), each one viewable, once they exist.
- **The send is the candidate's click.** While the agent fills, the lock cancels every send, as today. Once the form is filled, the lock lets the candidate's send through, after reading the tab's fields. It also reads them at each « Suivant » of a form in several pages. The read never blocks or delays the send by more than 2 s. When the confirmation shows (`isConfirmed`), the application is sent, actor `candidate`, with each changed field recorded as a correction (as in #556), and written back to Notion.
- **Autonomy.** A copilot application counts at the answers and full-application levels (ADR 0004): its corrections are the fields changed between the fill and the send. One whose fields were not read before the send counts at no level. This amends ADR 0004.
- **No agent sends.** The agents have no tool that sends; a copilot application has no send authorization; fast apply and autosend are unchanged (ADR 0003, 0004, 0012).
- Amended by [ADR 0019](0019-code-fills-what-it-read.md): the extension reads the candidate's tab and fills what it read by code, the known fields first, the answers and files once drafted; the agents fill only what code leaves.
- Amended by [ADR 0023](0023-the-candidate-takes-over-a-form-an-agent-filled.md): a form an agent filled in its own tab becomes copilot's when the candidate takes that tab over.
- Amended by [ADR 0024](0024-a-click-the-candidate-makes-is-never-cancelled-where-no-agent-works.md): the candidate's click passes before the form is filled too, unless an agent works in the tab, and what they send is recorded from any state.
- Amended by [ADR 0028](0028-an-application-given-another-tab-is-filled-again-there.md): given another tab, an application in progress goes on from its step there, everything filled again; a validated one is refused.

## Considered options

- **Copilot in a new tab next to the candidate's.** Less change to the hook, but the candidate asked to fill the offer they have open. Kept as the fallback if Claude in Chrome cannot work in a tab it did not open.
- **Triage first, then copilot.** Rejected: the candidate already chose the offer by opening it; triage would add about 20 s for nothing.
- **Warn on a duplicate and let the candidate go on.** Rejected: an application sent twice to one company costs more than a refusal.

## Consequences

- A copilot application records no labels at the answers gate; at the send, once the fields are read, one answers-level label per filled drafted answer and one full-application `validated` label are recorded from the corrections, so the answers and full-application levels learn from what was sent.
- A site that sends through its own script, with no `submit` and no send control, sends without its fields being read: the application is sent, with its corrections « not read ».
- Taking over the candidate's tab depends on Claude in Chrome acting in a tab it did not open. This is checked live before that issue is built.
