# A CI repair pushed while a failed review waits for its fix gets no verdict

ADR 0015 gives every new head a verdict, `Fix CI:` commits and merges of `main` included, and counts a `changes needed` on them toward the 3 failed reviews. That holds after a `ready to merge`. After a `changes needed`, it counts one failed review twice: on #934 the CI fixer pushed `Fix CI:` commits while the review fixer was still working, and the reviewer posted a second `changes needed` for the same findings, which escalated to Opus for nothing. This amends ADR 0015 on this point (owner, 16 Dec 2026).

- **No verdict.** When the latest verdict is `changes needed` and every commit since the head it reviewed, merges and `main`'s own commits left out, starts with `Fix CI:`, the reviewer skips the head (`tools/review_scope.py`) and the sweep does not start it again (`tools/pr_restart.py`). Such commits cannot have fixed the findings, and such a head cannot merge itself anyway.
- **Read in the next delta.** The next push that is not only CI repairs is reviewed from the head the latest verdict reviewed, so the skipped commits are read with the review fix. A run that skipped its head reviewed nothing, even when it ended green.
- **A verdict that cannot be read fails the run.** It never skips a review.

## Considered options

- **Keep a verdict on every head, but not count a `changes needed` on CI repairs.** Rejected: it still starts a review fixer, at Opus after the first, on findings already being fixed.
- **Hold the CI fixer while a review fix is pending.** Rejected: the two fixers repair different things and can run side by side; holding one only slows the PR.

## Consequences

- The reviewer's delta must read both parents of a merge, `main`'s own commits left out (`git log --no-merges ^origin/main`, not `--first-parent`), so a review fix merged with CI repairs in either order is read. Agents may not edit workflows: the owner changes `agent-reviewer.yml`.
- If the review fixer stops on an error after a CI repair was pushed, the sweep's fixer restart still waits for no commit since the verdict, as does `agent-fixer.yml`'s own gate on a dispatch; the owner starts it.
