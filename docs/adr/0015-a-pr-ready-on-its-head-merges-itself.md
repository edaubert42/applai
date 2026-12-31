# A pull request found ready on its last commit merges itself

ADR 0010 opened auto-merge only for small, normal agent pull requests ready at their first review. In practice the owner approved every pull request the reviewer found ready, and no auto-merge ever landed: the `main: owner approves` ruleset requires the owner's code owner review, which the workflow's token cannot give. This ADR amends ADR 0009 and 0010.

A pull request of this repository, from any branch and `hard` included, merges itself when all of these hold: the latest reviewer verdict is `Verdict: ready to merge`, a reviewer run on the pull request's current head posted it, and every check of the pull request is green. A push after the verdict, a red, pending or cancelled check, or a later `changes needed` keeps it open. A pull request that changes `.github/`, `tools/`, `docs/adr/` or a `CLAUDE.md` still waits for the owner: these are the gates, this job and the agents' rules, and a change to them must not approve itself. The 150-line cap, the first-review rule and the migrations rule of ADR 0010 are dropped. `AUTO_MERGE` stays the owner's off switch.

The merge is a job without a model (`agent-merge.yml`, `tools/auto_merge.py`). It merges with the owner's fine-grained token, `MERGE_TOKEN`, held in a `merge` environment that only `main` reaches. So the code owner rule still stops every agent: no agent workflow reads that token, and no agent gets a tool that merges. Sending stays out of every agent's reach (ADR 0003).

## Considered options

- **GitHub's native auto-merge, with the approval rule dropped.** Rejected: any agent token that can write pull requests could then merge one, before any review.
- **A dedicated GitHub App as a ruleset bypass actor.** Narrower identity, but about five setup steps for the owner; the token in a `main`-only environment is one.

## Consequences

- The owner creates the token (this repository, Contents and Pull requests: read and write, with an expiry date) and saves it as `MERGE_TOKEN` in the `merge` environment. Until then, nothing merges itself.
- A merge as the owner starts agent-unblock and agent-learner like a merge by hand.
- A `Fix CI:` commit or a merge of `main` gets a new verdict on the new head, like any push (issue #714), so it can merge itself too. A `changes needed` on a `Fix CI:` commit counts toward the 3 failed reviews.
- Amended by [ADR 0017](0017-a-ci-repair-is-not-a-second-failed-review.md): while the latest verdict is `changes needed`, a head with only `Fix CI:` repairs and merges of `main` since gets no verdict, so one failed review counts once.
- Amended by [ADR 0021](0021-a-pr-that-only-lowers-the-structure-baseline-merges-itself.md): a pull request whose only change to the gates or the rules lowers `tools/structure_baseline.txt` merges itself too.
- Amended by [ADR 0022](0022-while-main-is-red-only-its-repair-merges-itself.md): while the latest run of CI or Frontend on `main` is red, only the pull request that closes the red-main issue merges itself.
- Amended by [ADR 0029](0029-agent-prs-go-on-without-the-owner-until-a-rule-is-at-stake.md): a pull request that changes only the screenshot tools or an ADR about the product merges itself too, and the agents hand over at the sixth failed review, not the third.
