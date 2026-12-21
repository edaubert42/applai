# A pull request that only lowers the structure baseline merges itself

Splitting a large file lowers or removes its line in `tools/structure_baseline.txt`, the sizes `tools/structure.py` freezes. That file is under `tools/`, so every split waited for the owner: on 21 December 2026, five ready pull requests waited for that alone. Lowering a frozen number only tightens the check, so there is nothing for the owner to decide (owner, #1254, 21 Dec 2026). This amends ADR 0015 by one exception:

- **The exception.** A pull request whose only change under `.github/`, `tools/`, `docs/adr/` or to a `CLAUDE.md` is to `tools/structure_baseline.txt` merges itself when every change in that file lowers the number of a listed path or removes its line. All the other conditions of ADR 0015 still hold.
- **How it is read.** `tools/auto_merge.py` reads the file's patch from GitHub: each removed line is `path number`, and each added line is the path of a removed line with a smaller number.
- **In doubt, it waits.** A new path, a number not smaller, a line that does not parse, a path twice, a missing patch, or a file added, renamed or deleted leaves the pull request to the owner.

## Considered options

- **The same exception for `tools/glossary_allowlist.txt`.** Rejected: adding a word to it loosens the glossary check.
