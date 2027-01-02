# applAI

A `CLAUDE.md` in a parent directory of this checkout may describe an unrelated project (e-commerce, SQLite, TypeScript). Ignore it here.

Read before working:

- `docs/plan.md`: architecture, milestones, working agreement.
- `GLOSSARY.md`: the words to use in code, docs and UI, and the synonyms to avoid.
- `docs/adr/`: decisions already taken. Follow them; propose a new ADR to change one.

## Rules

- **Fictional candidate only.** Code, tests, fixtures, commits, PR text and screenshots use invented people and companies. The real candidate's data lives in a private repository, is reached only through `APPLAI_DATA_DIR`, and is never copied here.
- **Sending is never an agent tool.** No agent gets a tool that submits an application (ADR 0003).
- **One English name per thing.** Issues, PRs, commits, branches, docs and identifiers name applAI's own buttons, screens and states by their English term (`GLOSSARY.md`, else `en.json`), never by their French label: `Take over`, not « Débloquer l'envoi ». The French label stands only in the glossary, in the texts shown on screen and their tests, and once in the issue's `## Labels` when it adds or rewords one. Words read in an ad, a mail or a site's form are data: quote them as written.
- **One issue, one branch, one PR**, at most 200 lines of code and 400 lines of tests (`tools/pr_size.py` warns; above 1000 or 2000 it is red until the owner's `big-ok`, [ADR 0029](docs/adr/0029-agent-prs-go-on-without-the-owner-until-a-rule-is-at-stake.md); a line moved unchanged from one file to another is not counted; a new `# fmt: skip` line fails it), tests first. PR title: `Area: outcome sentence`. Fill in `.github/pull_request_template.md`: at most 150 words, CI checks it. To change a description, rewrite it; never append to it. Push only to your branch; the owner merges, except what merges itself (ADR 0015).
- **Smallest complete change.** Reuse existing helpers and patterns; skip speculative abstractions, wrappers, or unrequested options. Never cut validation, error handling, tests, or security.

## Tests

- One test per acceptance criterion of the issue, written first and seen failing.
- Tests go through the public interface and touch real things: a real SQLite database in a temporary directory, real migrations, the real HTTP app. A test that would still pass with the feature broken proves nothing; mocks are for the network and for model calls only.
- For each call in a change that can fail (HTTP request, model call, validation, a step of a state machine), write a test that makes it fail through the public interface and asserts three things: the failure is recorded where the owner can see it, the state does not move as if it had succeeded, and a retry is safe (nothing is sent or submitted twice).
- Code that reads shared state, then writes it (scan errors, saved pages, locks, send reports), must hold when two runs overlap: it re-reads or merges at write time, or serialises the runs, and never replaces what another run wrote. A test starts two overlapping runs through the public interface and asserts that neither run's data is lost.
- A change that sets, clears or reads a state, flag, error or lock lists every other path that enters or restarts it (retry, reopen, supervisor or alarm restart, worker restart, a second run, a by-hand takeover, the lock held by another run) and writes one test per path the changed value can reach, through the public interface; a path it cannot reach gets no new test: the PR names it in one line with why. Each test asserts the stale value is cleared or kept on purpose, and that the state does not read as success. The PR lists the paths it covers in its description or tests.
- A change to how code picks what to click or tick on a form page lists the near-misses it must leave alone (a refusal or unrelated sentence with the same words, another kind of send control, a neighbouring button, several matching controls with none named) and tests each one through the public interface. When unsure, the code leaves the control alone and the result does not read as success.
- A change to how code decides something from the words of an ad or a mail (contract, company, title, reply) first lists, and tests through the public interface: the same words used in another sense (« apprentissage fédéré », « early stage »), the same words about someone or something else (a manager of a « stagiaire », a similar offer on the page), the ways the wanted phrase is written (order, accents, middle dot, line break, non-breaking space) and a name that holds a generic word (« Groupe X »). A case that passed before the change still passes. When unsure, the code decides nothing.
- Code that reads a form page's text to match or compare it reads what the candidate sees: shadow roots and slotted text included, `<style>` and `<script>` text (SVG ones too) never, and two compared texts read the same way. It reuses an existing reader such as `textOf` (`extension/send.js`) where it can, and its test uses a page with a shadow root, a slot and a `<style>`.
- A change that finds again an item read earlier (a box on the application form, a paragraph of a text, a file slot) uses a key that no other item shares and that still holds after a redraw or a new draft, never by its label, its position or part of its name alone. Its test uses two items that look alike (for example two boxes with the same placeholder on the fictional candidate's application form), or a list that changes between the read and the write, and asserts that only the intended item is read or written.
- A change that adds, rewords or reuses a message shown to the candidate, or adds a value that an existing one is shown for, lists every cause and state that shows it (each error code, status and warning, assisted and copilot applications) and every screen that reads it (web app and side panel). For each case the sentence is true and the next step it names works, else that case gets its own sentence. One test per case, through the public interface.
- Test data is the fictional candidate's.

## Checks

The gates are the steps of `.github/workflows/ci.yml` and, for `frontend/`, of `frontend-ci.yml`; run them locally and have them green before opening a PR. Before any push, also run `python3 tools/denylist.py` with `APPLAI_DATA_DIR` set (the candidate's own terms) and `python3 tools/pii.py` (any real-looking e-mail, phone number or document). Both fail without printing the value. Fictional contact details use `example.org` and phone numbers ending in `00 00 00 00`. Agents running in GitHub Actions have no `APPLAI_DATA_DIR`: they skip the denylist, which CI runs on their PR.

## Agents that build applAI

Agents in `.github/workflows/agent-*.yml` build applAI from GitHub issues ([ADR 0009](docs/adr/0009-agents-build-applai-from-issues.md)): the coder builds an issue labeled `ready-for-agent` once every issue in its `Blocked by` is closed (the owner may label a whole backlog at once), when the coder stops with questions the answerer answers what the sources settle and starts it again (the owner's reply to the rest, or to the answers, starts it too), the reviewer reviews each PR, the fixer answers the owner's `@claude`, repairs red CI on `agent/*` branches, applies the reviewer's `changes needed`, and merges `main` into an agent PR that falls in conflict with it (the sweep starts it: GitHub runs no CI on such a PR). A coder, answerer, fixer or reviewer run stopped by an error of the model's API, the usage limit among them, starts again from the sweep (on its cron, and after each run of CI or of an agent, 10 minutes apart at least) once Claude responds to a one-turn probe, 3 times a UTC day at most (so a quota outage never burns the daily cap). A coder cut at its time limit starts again once; cut again, the owner splits the issue. After each merged PR, the learner reads what went wrong on recent ones and may propose a rule or a check as an issue labeled `lesson`; it only reads, and the owner accepts a lesson by labeling it `ready-for-agent`. Difficulty is measured, not only guessed: after a second failed review the PR becomes `hard` and Opus takes over; after a sixth, the agents stop and hand over to the owner ([ADR 0029](docs/adr/0029-agent-prs-go-on-without-the-owner-until-a-rule-is-at-stake.md)). Agents push branches and open PRs; they never merge. A job without a model merges a PR whose latest reviewer verdict is ready on its head once every check is green, unless it changes `.github/`, `tools/`, `docs/adr/` or a `CLAUDE.md` ([ADR 0015](docs/adr/0015-a-pr-ready-on-its-head-merges-itself.md)); the owner merges the rest. While CI or Frontend is red on `main`, an issue labeled `red-main` says so, and only the PR that closes it merges itself ([ADR 0022](docs/adr/0022-while-main-is-red-only-its-repair-merges-itself.md)).

Two changes to these files merge themselves too ([ADR 0029](docs/adr/0029-agent-prs-go-on-without-the-owner-until-a-rule-is-at-stake.md)): the screenshot tools (`tools/screenshot.py`, `panel_screen.py`, `demo_gif.py`, `ui_labels.json`), and a change to an ADR about the product (`PRODUCT_ADRS` in `tools/auto_merge.py`) that speaks of nothing the owner decides (`OWNERS_WORDS`). A new ADR and every other one wait for the owner.

How agents work on a PR:

- A PR comment is short: outcome first, then at most 5 short lines or a short checklist. No paragraphs. Details go in the commit message or inline comments.
- A review reports only what blocks a merge: at most 5 findings, at most 3 lines per inline comment. Minor points share one non-blocking line. A bug blocks, even a rare one.
- A tool you need is on `main` but not on your branch: `git merge origin/main`, then go on. Never rebase, never force-push.
- A new migration takes the next number after the last one on `main` and writes its file name without `.py` (e.g. `0079_offer_notified`) in `src/applai/migrations/HEAD`. A conflict on that file means another PR took the number: merge `origin/main` and take the next one.

An issue is `hard` when any of these holds; otherwise it is normal:

- it touches a rule that protects the candidate: sending, the gates, autonomy levels, fact citation (ADR 0003, 0004, 0008);
- it designs a state machine, concurrency, or a migration that changes existing data;
- it designs an agent's prompt or tools, or changes what the bench measures;
- it touches security: secrets, authentication, the agent workflows;
- no existing pattern in the code shows how to do it.

The owner questions a `hard` issue (numbered questions, a recommended answer each) before it is labeled `ready-for-agent`: most review rounds come from an unclear issue, not from the code. Once the owner has answered every question, the session that wrote the issue puts the answers in it and labels it `ready-for-agent` itself, without asking again.

Whoever writes or labels an issue first reads the code each acceptance criterion touches, and puts in that questioning the questions the coder would ask: a state or transition that does not exist, a criterion an ADR contradicts, a step the issue leaves to no one.

A split of a file into modules, when it only moves code, is one issue (one PR), not one issue per module: moved lines are not counted.

Target image for a frontend issue (optional):
1. Draw the mock-up in an HTML file and render it: `uv run python tools/screenshot.py --html /tmp/mock.html /tmp/target.png`.
2. Push it to the `screenshots` branch as `issue-<n>/target.png` (`uv run python tools/screenshot.py --target <n> /tmp/target.png`) and link the image in `## Target`.
3. When a hand-written frontend issue omits `## Target` and the coder asks, the answerer draws and attaches it.

| Agent | Normal | `hard` |
|---|---|---|
| Coder | Sonnet 5.6, effort high | Opus 5.6, effort high |
| Answerer (coder's questions) | Sonnet 5.6, effort medium | Opus 5.6, effort high |
| Reviewer | Sonnet 5.6, effort medium | Opus 5.6, effort high |
| Fixer (`@claude`) | Sonnet 5.6, effort medium | Opus 5.6, effort high |
| Fixer (red CI) | Sonnet 5.6, effort medium | Sonnet 5.6, effort medium |
| Fixer (review) | 1st failed review: Sonnet 5.6, medium | 2nd to 5th: Opus 5.6, high, and the PR becomes `hard` |
| Learner (merged PR with findings) | Sonnet 5.6, effort medium | Sonnet 5.6, effort medium |

`gh pr edit` fails on this repository; edit a PR's title or description with `python3 tools/edit_pr.py <n> --title <title> --body-file <file>`. Agents never close or merge a PR: say what blocks you in a PR comment instead.
