# Agent pull requests go on without the owner until a rule is at stake

An issue labeled `ready-for-agent` should reach `main` without the owner being asked (owner, #1559, 31 Dec 2026). Of the last 150 merged agent pull requests and the 4 open ones (20 to 31 December 2026), 87 stopped for a human:

| Cause | Pull requests | Total wait | Longest |
|---|---|---|---|
| Red `size` check until the owner's `big-ok` | 52, all accepted | 246 h | 33 h |
| Third failed review | 15 | 113 h | 20 h |
| Change to `.github/`, `tools/`, `docs/adr/` or a `CLAUDE.md` | 26 | 68 h | 19.5 h |
| Structure baseline lowered, solved since by ADR 0021 | 19 | 7 h | 2 h |
| Red `main`, 5 times: every merge waits for its repair | 2 ready meanwhile | 2.6 h, the 5th still red | 1.4 h |

A pull request can stop for several causes. This amends ADR 0015, 0017 and 0022:

- **Size warns, and turns red at 5 times the limit.** Above 200 lines of code or 400 of tests, the check warns and the reviewer refuses every line the issue does not ask for. Above 1000 or 2000, it is red and only the owner's `big-ok` passes it: 1 of the last 33 large pull requests. A new `# fmt: skip` line still fails.
- **Opus fixes until the sixth failed review.** The first is fixed by Sonnet, the second to fifth by Opus; the sixth hands over to the owner. From the third on, the fixer reads the earlier verdicts and repairs their shared cause. 10 of the 13 pull requests merged after three failed reviews were ready before a sixth, but repaired from the owner's sessions: that the fixer does as well is not proven yet.
- **The screenshot tools merge themselves.** `tools/screenshot.py`, `tools/panel_screen.py`, `tools/demo_gif.py` and `tools/ui_labels.json` only draw images: they hold no rule a pull request is judged by.
- **An ADR about the product merges itself**, unless a line it changes speaks of sending, locks, gates, autonomy, facts, private data or merging. It records what its issue decided; the reviewer refuses one that says more. Of the last 7 pull requests held by an ADR alone, 1 would have merged itself: the others were about sending or facts.
- **A red `main` starts the coder.** The job that opens the `red-main` issue labels it `ready-for-agent` and starts the coder. On that issue only, the bot's label counts as the owner's.

## What still waits for the owner

- **What judges or merges a pull request**: `.github/`, every other file of `tools/`, every `CLAUDE.md`. A change there never approves itself.
- **The ADRs on sending, autonomy, facts, private data and the agents that build applAI**: 0001, 0003, 0004, 0008 to 0017, 0021 to 0026 and this one. So does a new ADR, or a change to another one, that speaks of these: code looks for the words, and holds the pull request when it cannot read the change.
- **More than 5 times the size limit, and a sixth failed review.**
- **A coder's question about sending, or about an issue that is wrong.**

No agent gets a tool that merges or that submits an application (ADR 0003), and `MERGE_TOKEN` stays in the `merge` environment.

## Considered options

- **Raise the size limit to 500 and 1000.** Rejected: 11 of the last 33 large pull requests would still wait, for a label the owner never refused.
- **Let the reviewer put `big-ok`.** Rejected: a label that every large pull request gets decides nothing, and an agent would hold the key to a gate.
- **Stop at the eighth failed review.** Rejected: 2 more of those 13 pull requests, for up to 5 more Opus runs each instead of 3.
- **Run the failed jobs of `main` again before opening the issue.** Rejected: it hides a flaky test instead of repairing it.
