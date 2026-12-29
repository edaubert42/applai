# The stored locks decide when the extension's worker does not answer

The send lock (ADR 0011) is on in every page until the extension's service worker answers that the tab is not an agent's. On 29 December 2026 the worker stopped answering a minute after the extension reloaded itself: every send button of every site was dead in the candidate's Chrome, with no message, while no application was locked. The owner's rule (28 December 2026) is that the lock stops agents, never the candidate. This amends ADR 0011; ADR 0003 is unchanged.

- **With no answer after 2 s, or none Chrome can deliver, `lock.js` reads the locks the worker stored.** None there, or only tabs lifted or already the candidate's to send in: no agent has a tab, so sends pass.
- **Any other lock stored, or a store that cannot be read, keeps every page locked**: a page does not know its tab's id, and an agent's site may have sent it to another host.
- **An agent never starts in a tab opened by this.** Its hook waits for the extension to report the lock set, which a silent worker never does, and which the worker does only once the lock is stored.
- **An answer that comes late still decides.**

## Considered options

- **Let sends pass after 2 s whatever is stored.** Rejected: an agent already in its tab could then send.
- **Pass on the hosts no stored lock allows.** Rejected: a site may redirect an agent's tab to a host its lock does not list.

## Consequences

- While an agent's lock is stored and the worker is silent, the candidate's sends stay cancelled on every site until the extension is reloaded.
