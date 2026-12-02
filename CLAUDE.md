# CLAUDE.md

Project: `curation-sync-mvp`. Read `SPEC.md` first; it is the source of truth. Follow its build order (§11) and stop at the review point after step 4.

## Conventions
- Python 3.11+, src layout, type hints, small functions, docstrings only where non-obvious.
- Minimal dependencies (`requests` at runtime). Don't add libraries without asking.
- `compare.py` stays pure: no network, no file I/O, no logging side effects beyond debug.
- Exact copy only. No AI/LLM calls, no trimming or rewriting of description text.
- Never write to the source view. Never write empty strings.
- Never log or print the API token. Keep all API paths/field names in one constants block.
- Quiet by default: obey the logging rules in SPEC §7 exactly.
- Overwrite protection (SPEC §6) is a hard requirement; add a test for every bypass you can think of.

## Workflow
- Run `pytest` and `ruff check` before declaring a step done.
- When an Alation API detail in SPEC §8 doesn't match reality, fix the constants block, note it in README under "API notes", and tell Noah.
- Ask before anything that writes to a real Alation tenant. Use `check`, `compare`, and `apply --dry-run` for all exploratory runs.
