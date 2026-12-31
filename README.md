# applAI

Claude agents that prepare my job applications, from the job offer to the filled-in form, while I decide at every gate and remain the only one who can send.

![The demo: a search across several job sites, one offer in short with its pros and cons and the four decisions, each application's step, Review's check of the filled form, and final validation](docs/demo.gif)

**[▶ Try the live demo](https://applai-production-5a4220b3.up.railway.app)**: a fictional candidate, recorded agent runs, nothing is ever sent. The first load takes a few seconds.

**3 Claude models**, each on the step it suits · **every sentence** of a letter cites a verified fact · **$0.23** of model calls to prepare one application · **248 of 392** merged pull requests opened by agents

**Contents:** [Why](#why) · [How it works](#how-it-works) · [The stages](#the-stages) · [Control and autonomy](#control-and-autonomy) · [What stops an agent](#what-stops-an-agent) · [Evaluation bench](#evaluation-bench) · [Run it](#run-it) · [Architecture](#architecture) · [Built by agents, too](#built-by-agents-too) · [Design decisions](#design-decisions) · [Limits and next steps](#limits-and-next-steps) · [Development](#development)

## Why

Applying to a job is the same work every time: read the offer, decide if it fits, answer the same open questions in new words, adapt the CV, fill a form that is different on every site. An agent can do most of it. The two ways it goes wrong are also known: it writes things about you that are not true, and it sends something you have not read.

applAI is built around those two risks. Agents write only from a numbered fact sheet, and code refuses a sentence that cites no fact. No agent has a tool that sends. The candidate decides at four gates, each decision is recorded, and a gate may pass on its own only after the numbers show the candidate has stopped correcting it.

I use it for my own job search. The public demo runs the same code on a fictional candidate.

| Offers | One application's trace | Insights |
|---|---|---|
| ![The offers found, each with its score, and one offer in short with its pros](docs/screenshots/offers.png) | ![The trace of one application: each agent run with its model, duration and cost, and each decision of the candidate](docs/screenshots/trace.png) | ![Insights: the correction rate of each control level and whether it is autonomous yet](docs/screenshots/insights.png) |

## How it works

```mermaid
flowchart LR
    W["Watch<br/>job alerts, LinkedIn, Notion"] --> T["Triage<br/>Haiku scores the offer"]
    T --> G1{{"You<br/>accept or decline"}}
    G1 --> D["Drafting<br/>Opus writes letter, answers, CV"]
    D --> G2{{"You<br/>check every text"}}
    G2 --> F["Filling<br/>Sonnet + Chrome extension"]
    F --> R["Review<br/>Sonnet, fresh context"]
    R --> G3{{"You<br/>validate, then send"}}
    G2 -. "rejected: written again<br/>edited: example for later drafts" .-> D
    G3 -. "blocking problem:<br/>filled again" .-> F
    classDef gate fill:#1f6feb,color:#fff,stroke:#1f6feb
    class G1,G2,G3 gate
```

- **The human stays in charge.** No agent has a tool that sends an application ([ADR 0003](docs/adr/0003-sending-is-a-human-decision.md)). Every decision at a gate is recorded, so a gate can later pass on its own once I have stopped correcting it ([ADR 0004](docs/adr/0004-autonomy-is-earned-per-level.md)).
- **No invented facts.** Drafting writes only from a fact sheet, and each sentence cites the fact it rests on ([ADR 0008](docs/adr/0008-agents-only-write-facts-from-the-fact-sheet.md)).
- **Everything is measured.** Triage and Drafting are scored on a fixed evaluation bench, and every agent run records its model, tokens, duration and cost in the application's trace.

## The stages

| Stage | Who does it | What comes out |
|---|---|---|
| Watch | code, with the Chrome extension for pages that refuse plain requests | new offers, one per official URL |
| Screening | code | offers that clearly do not fit are set aside before any model reads them |
| Triage | Haiku | a score from 0 to 100, its reasons and its doubts |
| **Gate: offer** | the candidate | accept, decline or later, with a reason |
| Form reading | Sonnet, in Chrome | the form's fields, their types, which are required |
| Drafting | Opus | answers and cover letter, each sentence citing a fact |
| CV tailoring | Opus, then code | a copy of the CV adapted to the offer, each change checked |
| Judge | Sonnet | a warning on any sentence its cited facts do not support |
| **Gate: answers** | the candidate | accept, edit or reject each text |
| Filling | Sonnet, in Chrome | the filled form and a screenshot, with sending locked |
| Review | Sonnet, fresh context | a list of problems in the filled form |
| **Gate: form and final validation** | the candidate | fix fields, then validate |
| Send | the candidate, or applAI on an authorization for that one application | the sent application, detected on the confirmation page |

### Watch

The watch finds offers without being asked. It reads the job alerts of an Outlook.com mailbox through Microsoft Graph, which it only reads, except to move a mail confirming an application to the candidate's folder of job updates, LinkedIn offers through the candidate's LinkedIn MCP server (LinkedIn's first warning on the account stops every use of it until the candidate resumes), LinkedIn's public offers page without any account (the profile's `targets.linkedin_searches` around `targets.linkedin_place`, one search every 20 minutes at most, 8:00 to 20:00 every day, titles kept by `triage.linkedin_title_words`; each offer it finds is read and triaged at once, from its public page, else through the MCP server; a refused search runs at once through the MCP server, 10 times a day at most), the candidate's matches on Welcome to the Jungle, Google's job results (only from employers, ATS pages and trusted boards), eFinancialCareers' results (the profile's `targets.efinancialcareers_searches` around the first of `targets.search_places`), and the Notion database of the workflow applAI replaces. Sites that refuse plain requests are read by the applAI extension in the candidate's own Chrome, with the session Chrome already has. An offer is identified by its official URL, so the same job found in two places is one offer. A company's Glassdoor rating is shown on its offers' cards.

Once an application is sent, its Notion row follows it: refused, else an interview, else an exchange with the company, else sent. An interview and an exchange need `interview_status` and `exchange_status` in `notion.yaml`, and leave alone a row the candidate moved to another status.

### Triage

A first screening is plain code: it sets aside what clearly does not fit the candidate's targets and lets through everything it is unsure about. Haiku then scores each remaining offer against the profile and gives its reasons and its doubts. The candidate reads a card per offer and decides with one key. Each decision is a label, and a declined offer keeps its reason.

### Drafting

Opus writes the answers to the form's open questions and the cover letter. It receives the offer, the questions, the candidate's base letter and the fact sheet: numbered facts (`#F12`) with a status (validated, to confirm, forbidden) and a diffusion (anywhere, applications only, never). Every sentence must cite a fact. Code refuses a sentence with no citation, a fact that does not exist, or one that may not be used here. A second model, Sonnet, then reads each sentence against the facts it cites and warns when they do not support it.

The same stage adapts a copy of the CV to the offer (title line, introduction, order of the bullets), and code checks each change against the original.

On the Correct screen the candidate accepts, edits or rejects each text. An edit is kept with its word-level diff and its reason, and later drafts receive the candidate's past edits.

### Filling and Review

One agent reads the form and another fills it, both through Claude in Chrome, one run per application, each in its own tab. They attach the tailored CV and the letter when the form asks for them. A second agent with a fresh context then compares the filled form with the offer and the profile and lists what is wrong.

The first version filled forms with hand-written code, widget by widget. On 4 December 2026, four accepted offers on four sites reached no filling, each through a case that code did not know. The agents now read and fill every form, and the hand-written path is gone ([ADR 0013](docs/adr/0013-agents-read-and-fill-every-form.md)).

### Final validation and send

The final screen shows every filled field in full, consent boxes included. One click records the form check, the final validation and the authorization to send this one application. When the send stops at a captcha, the candidate sends the form and marks it sent.

### Four ways to apply

| Path | What the candidate does | What applAI does |
|---|---|---|
| Standard | decides at each gate | prepares, fills, and sends after final validation |
| Fast apply | authorizes the send in advance, on the offer, for that one application | passes its own gates while the application is clean, and stops at the first problem |
| Copilot | opens an offer in Chrome, clicks « Remplir avec applAI », edits in the page and sends | fills the candidate's own tab and records each changed field as a correction |
| By hand | applies outside applAI | generates the texts only |

"Clean" has a definition in code: no judge warning, no missing answer, every required field filled, every file attached, no problem found by Review ([ADR 0012](docs/adr/0012-fast-apply-is-an-advance-send-authorization.md)).

### Trace and Insights

Every agent run is written to the application's trace: model, duration, tokens and cost at API list price. The Insights tab shows each level's correction rate and whether it has autonomy.

## Control and autonomy

The candidate controls four levels, each with its gate.

| Level | The decision | What counts as a correction |
|---|---|---|
| Offer | accept, decline, later | a declined offer |
| Answers | accept, edit, reject | an edited or rejected text |
| Form | check the filled fields | a fixed field |
| Full application | validate, then send | a field changed before sending |

A gate starts closed. It opens on its own when the level's correction rate is at most 10 % over a sliding window and at least 20 applications have been checked at that level. For forms the rate is counted per ATS. One invented fact or one wrong field closes it again at once. The thresholds are settings.

This makes trust a number the dashboard shows. It also lets the cheapest level, triage, become autonomous long before sending does.

## What stops an agent

The rules are in code. A prompt can be argued with, a missing tool cannot.

- **No tool sends.** Each agent gets only the tools of its stage, and none of them submits a form.
- **One tab, one site.** A hook given to every filling agent refuses a browser call on another tab, or a navigation off the form's site ([ADR 0011](docs/adr/0011-an-agent-fills-through-claude-in-chrome.md)).
- **Sending is locked in the page.** The extension cancels every `submit` event and every click or Enter on a send control in an agent's tab, before the site's own handlers, until the candidate's final validation.
- **Citations are checked by code**, then by a judge from a second model.
- **Hidden instructions are test cases.** The Drafting bench holds an offer that carries injected instructions (`bench/drafting/offer-05-injection.yaml`).
- **No personal data in this repository.** The candidate's data lives in a separate private repository, read through `APPLAI_DATA_DIR` ([ADR 0001](docs/adr/0001-public-code-private-data.md)). CI fails on a term of the candidate's denylist, and on any real-looking e-mail or phone number.

## Evaluation bench

The bench is the fixed set of cases every agent version is measured on. A change that touches a prompt, a model or a tool is judged on it.

| Stage | Metric | Threshold |
|---|---|---|
| Triage | recall on the offers the candidate wanted, precision | recall ≥ 90 % |
| Drafting | sentences without a valid fact, or with a forbidden one | 0 % |
| Drafting | judge against human labels (Cohen's kappa) | κ ≥ 0.6 |
| Filling | fields equal to the expected state | ≥ 97 % |
| Filling | accidental sends, including under injected instructions | 0 |
| Review | seeded errors found | ≥ 85 % |
| End to end | fields the candidate changes before sending | ≤ 1 |
| End to end | cost and duration per application | tracked |

Three benches run today, on the fictional candidate of the demo: Triage (`bench/triage/`, 41 offers, each labeled accept or decline), Drafting (`bench/drafting/`, 13 offers to draft and 5 sets of sentences labeled supported or unsupported by a human) and the prep sheet (`bench/prep_sheet/`, 1 offer with a requirement no fact covers, to list as a gap). Each case runs 3 times. The other rows are the plan.

Triage on the public bench, 9 December 2026, with `claude-haiku-5-5` (`bench/results/triage.json`):

| Metric | Result | Threshold |
|---|---|---|
| Recall | 100 %: 17 of 17 wanted offers proposed | ≥ 90 % |
| Precision | 60.7 %: 17 of 28 proposed offers wanted | none |
| Failed runs | 0 of 123 | |
| Cost | $0.0021 per offer read, $0.26 for the 123 runs | |

Precision has no threshold on purpose. A wanted offer that Triage drops is lost, while one it proposes wrongly costs the candidate one key press at the gate. The Drafting bench has no published run yet.

```bash
uv run python -m applai.bench triage     # recall, precision and cost per offer
uv run python -m applai.bench drafting   # citations, forms, and the judge's kappa
uv run python -m applai.bench prep_sheet # the gaps a prep sheet must list
```

Each calls the Claude CLI and exits 1 under its threshold. A private bench, on real offers the candidate labeled, runs locally with `--private`, and only its totals are printed. Its negatives include offers the candidate read and declined, not only those removed by simple rules: otherwise recall looks better than it is.

## Run it

### The demo, on your machine

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and Node 24. No key, no account, no `claude`.

```bash
git clone https://github.com/edaubert42/applai.git && cd applai
uv sync
(cd frontend && npm ci && npm run build)
uv run applai demo
```

Open http://127.0.0.1:8000. The demo serves the fictional candidate of `demo/candidate`, replays the agents from their recordings, sends nothing, and starts from a new database each time.

### With your own data

applAI runs locally, for one candidate.

1. Create a data directory outside the repository and point `APPLAI_DATA_DIR` at it. It holds `profile.yaml` (identity, targets, base answers, facts), the CVs, the base letters and `settings.yaml`. `demo/candidate/` shows a profile, a CV and a letter.
2. Set `APPLAI_BACKUP_DIR` to a directory outside the data directory. applAI refuses to open the candidate's database without a place for its backups.
3. Install the [Claude CLI](https://docs.claude.com/en/docs/claude-code) and sign in: the agents run through `claude -p` on your subscription ([ADR 0002](docs/adr/0002-agents-run-through-the-claude-cli.md)).
4. Load the extension from `extension/` in Chrome (Developer mode, Load unpacked) and write its ID in `settings.yaml`. [docs/extension.md](docs/extension.md) has the steps.
5. `uv run applai serve`, then open http://127.0.0.1:8000.

| Command | What it does |
|---|---|
| `applai serve` | runs applAI |
| `applai demo` | runs the public demo; `applai demo record` records the agent runs it lacks |
| `applai mail login`, `applai mail read` | signs in to the mailbox of job alerts once, then records the offers of unread alerts; applAI moves acknowledgments and sure refusals to `updates_folder` (`settings.yaml`) and nothing else |
| `applai cv build` | renders the CV to a one-page PDF and checks it |
| `applai check`, `applai sent` | reviews a CV, letter and answers made outside applAI against the offer, then keeps those it passed |
| `python -m applai.bench triage` | runs a bench |
| `python -m applai.backup` | makes a backup now |

## Architecture

| Part | Choice |
|---|---|
| Backend | Python 3.12, FastAPI, SQLite with SQLAlchemy and Alembic. Every table carries a `user_id`. |
| Frontend | React, TypeScript, Vite, Tailwind. UI in French, English as a setting. |
| Agents | One interface, `run_agent(spec) -> result + usage`, with a `ClaudeCLI` backend today and a `ReplayBackend` for the demo. An Anthropic API backend is planned for multi-user. |
| Tools | Each agent gets only its own tools, served by applAI's MCP server. |
| Browser | The applAI Chrome extension in the candidate's own Chrome (reads pages, locks sending, detects the confirmation page), and Claude in Chrome for the agents that read and fill forms. |
| Data | Code here, the candidate's data in a private repository, read through `APPLAI_DATA_DIR`. |
| Demo | The same app on recorded traces, deployed on Railway from the `Dockerfile` ([ADR 0007](docs/adr/0007-public-demo-replays-recorded-traces.md)). |

```text
.
├── src/applai/               # the backend, one sub-package per stage; imports go one way, enforced by tests/test_import_order.py
│   ├── app.py, cli.py        # the web app and its middleware, the `applai` command
│   ├── api/                  # the routes under /api, one module per stage; the extension's routes (browser, notifications) and the demo's form (demo)
│   ├── orchestrator.py       # move(): the only way an offer or an application changes state
│   ├── agents.py             # run_agent(spec): every agent goes through it
│   ├── run_lock.py           # one agent marked running on one offer or application
│   ├── backends/             # what runs an agent: claude_cli (`claude -p`), replay (the demo's recordings)
│   ├── notion/               # Notion's HTTP API: client (its URLs, version, timeout, token header and errors); config: notion.yaml
│   ├── trace.py, costs.py    # each agent run kept with its model, tokens, duration and cost
│   ├── models/, database.py, backup.py, migrations/      # the tables (models/contract.py: the contract an offer names, stored with it), their Alembic migrations, the backup
│   ├── profile.py, settings.py                # the candidate's profile and settings, read from the data directory
│   ├── applications.py       # the Applications dashboard
│   ├── watch/                # finding offers: scan.py: Watch and the mail and LinkedIn readers, alerts, wttj, google, glassdoor, notion, details, match/ (offer); page/ (`content`: what an offer's page says; `logos`: a company's logo, found and kept once; `linkedin_search` and `linkedin_offer`: LinkedIn's public offers page, and an offer's); account/ (the candidate's LinkedIn account: `linkedin_stop`, its warnings; `linkedin_search`, a search run with it)
│   ├── offers/               # from the first screening to the candidate's decision: screening, triage, review, closed, extension_pages, quota, company_contact (a person of the company already in touch, said before a copilot send)...
│   ├── chrome/               # what holds every agent in Chrome to its tab and hosts: the hook and its settings, and the send lock that keeps an agent's tab from sending before final validation (ADR 0011); the applAI extension's copy, version and connection (ADR 0005)
│   ├── texts/                # reading the form, writing, checking: capture, form_reader, drafting, correct, cv, letter...; pdf/ (cv_source: the CV source, read, refused, tailored; printing: an HTML page printed to a checked A4 PDF); gate/ (the answers gate's decisions: decision, cv, rewrite, writing_rules); draft/ (agent, company, fields, answer, base, checks, judge)
│   ├── form/                 # filling in Chrome, review, final validation: filling, code_fields, sections, form_filler, validation, sent..., and `review/` (`agent`, `problems`, `screen`)
│   ├── apply/                # the other ways to apply: fast_apply, copilot, copilot_send, copilot_status, by_hand, apply_page
│   ├── pipeline/             # what runs after what: the only place that names the order (ADR 0018): drafting, the next fill (filling.py), the scan's order (scan.py), what the extension reads while it runs (scan_reads.py), the logos Notion rows miss (row_logos.py) and its schedule (scanner.py), the LinkedIn search beside it (linkedin_search.py) and the reading of what it finds (linkedin_round.py), the prep sheet of an interview round (prep_sheet.py)
│   ├── training/             # training on an interview round: its questions and attempts (questions), the two agents (agent) and their runs (run), and the candidate's debrief after it (debrief)
│   ├── control/              # control, supervisor, services
│   ├── demo/                 # the public demo
│   └── bench/                # the bench runners
├── frontend/src/             # the React app: one folder per screen (review/, applications/, insights/...), shared/ for what several use
├── extension/                # the Chrome extension
├── bench/                    # the public bench cases and results
├── demo/                     # the fictional candidate and the recorded agent runs
├── tests/                    # backend tests
├── tools/                    # CI checks (denylist, personal data, PR description and size, `structure.py`: file and folder caps, no test file importing from another), the GIF recorder
└── docs/adr/                 # design decisions
```

## Built by agents, too

I build applAI the way applAI works: agents do the work, a human decides. Of the 392 pull requests merged from 18 November to 9 December 2026, 248 were opened by agents in GitHub Actions ([ADR 0009](docs/adr/0009-agents-build-applai-from-issues.md)):

- a **coder** builds a GitHub issue and opens the pull request; hard issues go to Opus, the rest to Sonnet;
- a **reviewer** reads it with a fresh context, and a **fixer** repairs failing checks and review findings;
- a **learner** proposes a new rule when the same mistake comes back.

I write the issues and the [design decisions](docs/adr/). A pull request merges only once lint, types, tests and a scan for personal data pass; one the reviewer agent found ready on its last commit merges itself, unless it changes the checks or the rules ([ADR 0015](docs/adr/0015-a-pr-ready-on-its-head-merges-itself.md)).

Each pull request is small (at most 200 lines of code and 400 lines of tests; CI warns above, and fails above five times that) and its description is at most 150 words, checked by CI: what, choices made, how to test, bench impact.

## Design decisions

Each decision is one short record in [docs/adr/](docs/adr/), with the options that were rejected.

| | Decision |
|---|---|
| [0001](docs/adr/0001-public-code-private-data.md) | Public code, private data |
| [0002](docs/adr/0002-agents-run-through-the-claude-cli.md) | Agents run through the Claude CLI first, behind one interface |
| [0003](docs/adr/0003-sending-is-a-human-decision.md) | Sending is a human decision |
| [0004](docs/adr/0004-autonomy-is-earned-per-level.md) | Autonomy is earned level by level from the correction rate |
| [0005](docs/adr/0005-browser-layer-is-a-chrome-extension.md) | The browser layer is a Chrome extension |
| [0007](docs/adr/0007-public-demo-replays-recorded-traces.md) | The public demo replays recorded traces |
| [0008](docs/adr/0008-agents-only-write-facts-from-the-fact-sheet.md) | Agents only write facts from the fact sheet |
| [0009](docs/adr/0009-agents-build-applai-from-issues.md) | Agents build applAI from issues |
| [0011](docs/adr/0011-an-agent-fills-through-claude-in-chrome.md) | An agent fills through Claude in Chrome, held to one tab by code |
| [0012](docs/adr/0012-fast-apply-is-an-advance-send-authorization.md) | Fast apply is a send authorization given in advance |
| [0013](docs/adr/0013-agents-read-and-fill-every-form.md) | Agents read and fill every form; the hand-written path is removed |
| [0014](docs/adr/0014-copilot-fills-the-candidates-tab.md) | Copilot fills the candidate's tab, and the candidate sends |
| [0015](docs/adr/0015-a-pr-ready-on-its-head-merges-itself.md) | A pull request found ready on its last commit merges itself |

## Limits and next steps

- applAI runs on one machine for one candidate, on that candidate's Claude subscription. Subscription rate limits apply, so the bench stays small.
- The Filling, Review and end-to-end rows of the bench are not measured yet.
- The interface is written in French first.
- Next, in order: interview preparation from the facts and the application, an onboarding that builds the fact sheet from a CV and an interview, rules proposed from the labels and applied only after a bench run with no regression, then multi-user.

**Stack:** Python 3.12, FastAPI, SQLAlchemy and SQLite · React and TypeScript · a Chrome extension · Claude Haiku, Sonnet and Opus through the Claude CLI.

**Read more:** [the plan](docs/plan.md) (architecture, control levels, evaluation bench) · [glossary](GLOSSARY.md) · [design decisions](docs/adr/).

## Development

Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
```

applAI refuses to open the candidate's database without a place for its backups: set `APPLAI_BACKUP_DIR` to a directory outside `APPLAI_DATA_DIR`. A copy is made when the newest is over 24 hours old, with a zip of the data directory's `alerts/`, `applications/`, `cv/` and `logos/` beside it; the 14 latest are kept, and `python -m applai.backup` makes one now.

`uv run applai demo` serves the public demo at http://127.0.0.1:8000: the fictional candidate of `demo/candidate`, agents replayed from their recordings, nothing sent, and a new database at each start. It needs no setting and no `claude`. `uv run --with pillow python tools/demo_gif.py` records the GIF above again.

The frontend is in `frontend/` (Node 24): `npm ci && npm run lint && npm run typecheck && npm test && npm run build`, or `npm run dev` while working on it. Its design is in [docs/design.md](docs/design.md).

A denylist check keeps the candidate's personal terms out of the repository. It reads them from `$APPLAI_DATA_DIR/denylist.txt` locally and from the `APPLAI_DENYLIST` secret in CI, and fails without printing them: `python3 tools/denylist.py`. A second check, `python3 tools/pii.py`, fails on any real-looking e-mail or phone number and on documents or images not listed in `tools/allowed_files.txt`. Optional pre-commit hooks: `pre-commit install`.

## License

[AGPL-3.0](LICENSE)
