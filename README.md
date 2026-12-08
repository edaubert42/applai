# ApplAI

Claude agents that prepare my job applications, from the job offer to the filled-in form, while I decide at every gate and remain the only one who can send.

![The demo: a search across several job sites, one offer in short with its pros and cons and the four decisions, each application's step, Review's check of the filled form, and final validation](docs/demo.gif)

**[▶ Try the live demo](https://applai-production-5a4220b3.up.railway.app)**: a fictional candidate, recorded agent runs, nothing is ever sent. The first load takes a few seconds.

**3 Claude models**, each on the step it suits · **every sentence** of a letter cites a verified fact · **$0.23** of model calls to prepare one application · **78 of 130** merged pull requests opened by agents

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
    classDef gate fill:#1f6feb,color:#fff,stroke:#1f6feb
    class G1,G2,G3 gate
```

- **The human stays in charge.** No agent has a tool that sends an application ([ADR 0003](docs/adr/0003-sending-is-a-human-decision.md)). Every decision at a gate is recorded, so a gate can later pass on its own once I have stopped correcting it ([ADR 0004](docs/adr/0004-autonomy-is-earned-per-level.md)).
- **No invented facts.** Drafting writes only from a fact sheet, and each sentence cites the fact it rests on ([ADR 0008](docs/adr/0008-agents-only-write-facts-from-the-fact-sheet.md)).
- **Everything is measured.** Triage and Drafting are scored on a fixed evaluation bench, and every agent run records its model, tokens, duration and cost in the application's trace.

## Built by agents, too

I build ApplAI the way ApplAI works: agents do the work, a human decides. Of the 130 pull requests merged from 18 to 26 November 2026, 78 were opened by agents in GitHub Actions ([ADR 0009](docs/adr/0009-agents-build-applai-from-issues.md)):

- a **coder** builds a GitHub issue and opens the pull request; hard issues go to Opus, the rest to Sonnet;
- a **reviewer** reads it with a fresh context, and a **fixer** repairs failing checks and review findings;
- a **learner** proposes a new rule when the same mistake comes back.

I write the issues and the [design decisions](docs/adr/). A pull request merges only once lint, types, tests and a scan for personal data pass; one the reviewer agent found ready on its last commit merges itself, unless it changes the checks or the rules ([ADR 0015](docs/adr/0015-a-pr-ready-on-its-head-merges-itself.md)).

**Stack:** Python 3.12, FastAPI, SQLAlchemy and SQLite · React and TypeScript · a Chrome extension · Claude Haiku, Sonnet and Opus through the Claude CLI.

**Read more:** [the plan](docs/plan.md) (architecture, control levels, evaluation bench) · [glossary](GLOSSARY.md) · [design decisions](docs/adr/).

<details>
<summary><b>Development</b></summary>

Python 3.12 and [uv](https://docs.astral.sh/uv/).

```bash
uv sync
uv run ruff check . && uv run ruff format --check . && uv run pyright && uv run pytest
```

ApplAI refuses to open the candidate's database without a place for its backups: set `APPLAI_BACKUP_DIR` to a directory outside `APPLAI_DATA_DIR`. A copy is made when the newest is over 24 hours old, with a zip of the data directory's `alerts/`, `applications/`, `cv/` and `logos/` beside it; the 14 latest are kept, and `python -m applai.backup` makes one now.

`uv run applai demo` serves the public demo at http://127.0.0.1:8000: the fictional candidate of `demo/candidate`, agents replayed from their recordings, nothing sent, and a new database at each start. It needs no setting and no `claude`. `uv run --with pillow python tools/demo_gif.py` records the GIF above again.

The frontend is in `frontend/` (Node 24): `npm ci && npm run lint && npm run typecheck && npm test && npm run build`, or `npm run dev` while working on it. Its design is in [docs/design.md](docs/design.md).

A denylist check keeps the candidate's personal terms out of the repository. It reads them from `$APPLAI_DATA_DIR/denylist.txt` locally and from the `APPLAI_DENYLIST` secret in CI, and fails without printing them: `python3 tools/denylist.py`. A second check, `python3 tools/pii.py`, fails on any real-looking e-mail or phone number and on documents or images not listed in `tools/allowed_files.txt`. Optional pre-commit hooks: `pre-commit install`.

</details>

## License

[AGPL-3.0](LICENSE)
