# A CI repair pushed while a failed review waits for its fix is not reviewed

One failed review must count once (owner, 16 Dec 2026). This amends ADR 0015: « a `Fix CI:` commit or a merge of `main` gets a new verdict on the new head » holds only when the latest verdict is `ready to merge`.

On #934 the reviewer asked for changes, and the CI fixer pushed its repair before the review fixer pushed its fix. The reviewer read the new head and asked for the same changes again. That second verdict started Opus on findings already being fixed, and left the pull request one verdict away from the hand-over to the owner, with one real failed review.

- **The rule.** While the latest verdict is `changes needed`, the reviewer skips a head whose own commits since the reviewed one are all `Fix CI:` repairs or merges of `main`: none of them can fix a finding. `tools/review_scope.py` decides it.
- **Nothing escapes the review.** The next push that holds any other commit is read as a delta from the head the `changes needed` verdict was given on, skipped repairs and merges included: a run that skipped its head reviewed nothing.
- **Nothing merges unreviewed.** A skipped head keeps `changes needed` as its latest verdict, so ADR 0015 never merges it.
- **A stopped review fixer starts again.** For the sweep and for the fixer's own check, a repair or a merge does not answer a `changes needed` verdict: an hour later the sweep starts the review fixer again (`tools/pr_restart.py`).
- **After `ready to merge`, ADR 0015 stands.** A repair or a merge of `main` gets a new verdict, and a `changes needed` on it counts toward the three failed reviews.
- **A fixer that answers without a push leaves the pull request to the owner**, as before. A repair pushed after such an answer no longer starts a new review.
- Amended by [ADR 0029](0029-agent-prs-go-on-without-the-owner-until-a-rule-is-at-stake.md): a `changes needed` counts toward six failed reviews, no longer three.
