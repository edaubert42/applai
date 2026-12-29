# One agent reads the web for company facts, and code keeps only what it reads there too

Drafting knows only the offer, so a cover letter cannot name anything the company did. A model asked for it would invent it, and no agent has a tool to look (ADR 0002). The owner decided on 29 December 2026 that applAI searches by itself, with no question to the candidate. This amends ADR 0002; ADR 0003 is unchanged: neither tool submits a form.

- **One agent, `company_reader`, gets WebSearch and WebFetch alone**, through `run_on_web`, a method of its own beside `run_in_chrome`. An `AgentSpec` still has no field for tools, and every other run keeps `--tools ""`.
- **It knows nothing of the candidate.** It is sent the company's name and the offer's title and description. A page that tricks it has nothing to take.
- **Code checks each fact.** The agent gives a sentence copied from a page and the page's address. Code reads the page again and keeps the fact only when the sentence is in its text. It connects to public hosts alone, each redirect checked, and drops a page that refuses, asks to sign in or is the offer's own.
- **It never blocks a letter.** It runs once, before an application's first cover letter. Nothing found is a normal result, stored; a failed run is in the trace, and Drafting goes on without it.
- **The demo and the bench reach no web**: their backends have no such run, or never ask for it.

## Considered options

- **Ask the candidate for a link or a reason.** Rejected by the owner: one more step for each application.
- **Trust the agent's own reading.** Rejected: in a trial on a real company, one page of three could not be read again.
- **Give Drafting the tools.** Rejected: it holds the candidate's facts, and a page could make it send them out in an address.

## Consequences

- The first letter waits up to 3 minutes more, for about $0.09.
- A page drawn by script, or one that refuses applAI, loses its fact.
- What the agent itself fetches is held by the CLI, not by applAI: only the facts kept are read under applAI's rules.
