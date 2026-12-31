# While main is red, only its repair merges itself

Two pull requests can each be green and leave `main` red once both are merged. Nothing acted on it: the fixer answers the runs of pull requests only, so later ones failed for a cause that was not theirs, and each was repaired on its own branch. From 1 to 22 December 2026, 14 CI runs on `main` ended red, whatever the cause (owner, #1345, 22 Dec 2026). This amends ADR 0015:

- **One issue.** When CI or Frontend fails on `main`, a job without a model (`red-main.yml`, `tools/red_main.py`) opens one issue labeled `red-main` that names the run and the commit. No other opens while it is open. The owner labels it `ready-for-agent`. Amended by [ADR 0029](0029-agent-prs-go-on-without-the-owner-until-a-rule-is-at-stake.md): the job labels it itself and starts the coder.
- **Merges wait.** While the latest completed run of CI or Frontend on `main` is red, `tools/auto_merge.py` merges only the pull request that closes that issue. A cancelled run does not count. The owner can still merge by hand.
- **Merges start again.** No check of a waiting pull request completes again, so a green run on `main` tries every open one. One in conflict with `main` is left to the fixer.

## Considered options

- **Bring each pull request up to date with `main` before its merge (#1346).** Rejected: it prevents the red run, but each merge would start CI and a reviewer again on every other ready pull request.
