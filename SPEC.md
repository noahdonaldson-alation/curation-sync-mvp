# curation-sync-mvp — Spec

Local Python CLI that copies curated **column descriptions** from one Alation view (the "mirror view") to its mapped table via the Alation Integration v2 APIs. Built and tested in a lab Alation environment first; every tenant-specific value is variable driven (§4.1). One view, one table, exact copy, safe by default. MVP scope: column **descriptions** only (titles and custom fields come later).

## 1. Goals and non-goals

**Goals**
1. `compare` (read-only, always run first): show only potential problems plus source/target counts.
2. `apply`: copy descriptions verbatim, fill-empty by default, with explicit overwrite acknowledgment.
3. Quiet logs by default; `-v` / `-vv` for troubleshooting. Local log file with run IDs.
4. Simple enough to read in one sitting. No AI/LLM calls anywhere. Exact copy only.

**Non-goals (MVP)**: multiple view/table pairs, scheduling, lineage lookup, Curation Automation, UI, database, workflow routing, table/schema-level copy (stub only, see §9).

## 2. Stack

- Python 3.11+, venv in `.venv` (PyCharm interpreter).
- Runtime deps: `requests`. Config via stdlib `tomllib`. CLI via stdlib `argparse`. Logging via stdlib `logging`.
- Dev deps: `pytest`, `responses` (HTTP mocking), `ruff`.
- Keep the dependency list this short unless there is a clear reason.

## 3. Project layout

```
curation-sync-mvp/
  CLAUDE.md                  # working conventions for Claude Code
  SPEC.md                    # this file
  README.md                  # quickstart (generate at the end)
  pyproject.toml
  config.example.toml        # committed; copy to config.toml (gitignored)
  .env.example               # ALATION_BASE_URL, ALATION_CLIENT_ID/SECRET (or ALATION_API_TOKEN)
  .gitignore                 # .venv, .idea, .env, config.toml, logs/, backups/
  src/curation_sync/
    __init__.py
    cli.py                   # argparse, exit codes, wiring
    config.py                # load/validate config + env
    alation_client.py        # HTTP, auth, retries, paging, PATCH + job polling
    models.py                # dataclasses: ColumnRecord, Plan, PlanItem, Summary
    compare.py               # pure functions: build Plan from source/target columns
    apply.py                 # backup, overwrite gate, batch write, verify
    logging_setup.py         # file + console handlers, verbosity, token redaction
    report.py                # console output formatting
  tests/
    test_compare.py
    test_apply_gate.py
    test_client.py
    fixtures/
  logs/                      # runtime, gitignored
  backups/                   # runtime, gitignored
```

`compare.py` must be pure (no I/O) so it is trivially unit-testable.

## 4. Configuration

`config.toml`:

```toml
[alation]
# base URL and credentials come from env: ALATION_BASE_URL, ALATION_CLIENT_ID/SECRET (or ALATION_API_TOKEN)

[source]            # the curated mirror view
ds_id = 0
schema = "VIEW_SCHEMA"
object = "vw_member_summary"    # view name

[target]            # the ETL table
ds_id = 0
schema = "TABLE_SCHEMA"
object = ""                     # blank = derived by naming convention -> t_member_summary

[mapping]
match = "name"                  # name = identical column name, case-insensitive
overrides_csv = ""              # optional: source_column,target_column for renamed columns
source_prefix = "vw_"           # object naming convention: view vw_<name> <-> table t_<name>
target_prefix = "t_"            # both "" = convention off, map objects explicitly

[run]
batch_size = 200
max_retries = 4
timeout_seconds = 30
page_size = 500                 # GET page size for column reads
job_poll_seconds = 2            # apply: async job poll interval
job_timeout_seconds = 300       # apply: give up waiting on a job
```

- Secrets only from env (or `.env` loaded manually in `config.py`; no extra dependency). Never log or echo the token.
- Validate at startup; fail fast with exit code 2 and a clear message naming the bad key.

### 4.1 Environments

- `--env NAME` or `CURATION_SYNC_ENV=NAME` selects `.env.NAME` + `config.NAME.toml`. A missing named `.env` file is a config error (no silent fallback).
- Precedence: defaults < config TOML < `.env` file < real env vars < CLI flags.
- Any key overridable as `CURATION_SYNC__<SECTION>__<KEY>`; `CURATION_SYNC_CONFIG` / `--config` picks the file.
- `ALATION_VERIFY_SSL` = `true` | `false` | CA bundle path (lab tenants may use self-signed certs).
- `[run]` also holds `page_size`, `log_file`, `backup_dir` (relative to the config file).
- Console output always begins with the environment name and base URL.
- Object naming convention (`[mapping] source_prefix` / `target_prefix`, e.g. `vw_` / `t_`): blank `target.object` is derived from `source.object`; an explicit target that doesn't match the derived name (case-insensitive) is a config error (exit 2). The convention applies to object names only; columns still match by name per `[mapping] match`.

## 5. Commands

```
python -m curation_sync check            # connectivity + auth + show both objects exist and column counts
python -m curation_sync compare          # read-only plan; problems + counts only
python -m curation_sync apply            # compare, then write (fill-empty only by default)
python -m curation_sync apply --allow-overwrite   # also overwrite non-empty, differing targets (needs acknowledgment)
python -m curation_sync apply --dry-run  # runs the full gate and shows what would be written; writes nothing
```

Global flags: `--config PATH`, `-v` (INFO), `-vv` (DEBUG), `--log-file PATH`.

### 5.1 `check`
Calls Alation read endpoints for the source and target objects, prints: reachable, auth OK, source column count, target column count. Purpose: first thing to run on a new tenant, and where API-shape surprises show up.

### 5.2 `compare` (default output is deliberately small)

Fetch all columns (name + description) for source and target, match per `[mapping]`, classify each source column:

| Class | Meaning | Shown by default? |
|---|---|---|
| `COPY` | Source has description, target description empty | Count only |
| `IDENTICAL` | Descriptions equal (compare after normalizing line endings only; no other trimming) | Count only |
| `OVERWRITE` | Source has description, target non-empty and different | **Problem**, listed. Reason says "same visible text, HTML/formatting differs" when only markup differs (e.g. rich text pasted with styles); still an OVERWRITE |
| `SOURCE_EMPTY` | Source description empty, nothing to copy | **Problem**, listed |
| `NO_TARGET` | Source column has no match in target | **Problem**, listed |
| `TARGET_ONLY` | Target column has no source match | **Problem**, listed (these are Tier 2 gaps later) |
| `AMBIGUOUS` | Case-insensitive name collision or multiple matches | **Problem**, listed |

Default console output:

```
Source: VIEW_SCHEMA.member_summary   columns: 42
Target: TABLE_SCHEMA.member_summary_t columns: 45
Matched: 40   To copy (fill empty): 31   Identical: 6   Would overwrite: 3

PROBLEMS (6)
  OVERWRITE     member_id      target has a different description
  NO_TARGET     load_ts        not in target
  TARGET_ONLY   etl_batch_id   not in source
  ...
Run 'apply' to copy 31 descriptions. Overwrites are skipped unless --allow-overwrite.
```

- Do not list `COPY` or `IDENTICAL` columns unless `-v`. With `-v`, also show source/target text for `OVERWRITE` (truncated to 80 chars; full text at `-vv` and in the log).
- Exit code 0 even when problems exist. Problems are information, not failure.

### 5.3 `apply`

Flow, in order, no skipping steps:

1. Run `compare` internally on fresh data and print the same summary.
2. If `OVERWRITE` count > 0 and `--allow-overwrite` is **not** set: those columns are skipped. Say so in the summary line.
3. If `OVERWRITE` count > 0 and `--allow-overwrite` is set: **overwrite gate** (§6).
4. Write a **backup** of the target's current column descriptions to `backups/<run_id>_<schema>.<object>.json` before any write.
5. Write in batches of `batch_size` via Integration v2 PATCH. Only `COPY` items, plus acknowledged `OVERWRITE` items.
6. Poll the returned job(s) to completion; treat any per-item failure as an error and record it.
7. **Verify**: re-read target columns and confirm each written value equals the source value byte for byte. Report `written`, `verified`, `failed`.
8. `--dry-run` stops after step 3 (gate still enforced so people practice it) and writes nothing, not even the backup.

Never write empty strings. Never write to a column that is classed `SOURCE_EMPTY`, `NO_TARGET`, `TARGET_ONLY`, or `AMBIGUOUS`.

## 6. Overwrite protection

Overwrite is opt-in and acknowledged against a **fresh count**, so a stale approval can't apply.

- Interactive: after showing the overwrite list (full list, not truncated, with old and new text), prompt:
  `Type OVERWRITE 3 to overwrite 3 existing target descriptions (anything else aborts):`
  Accept only the exact string `OVERWRITE <n>` where `<n>` is the current overwrite count.
- Non-interactive (no TTY): require `--confirm "OVERWRITE 3"`. Mismatch or missing → abort.
- Abort path: exit code 4, nothing written, log one WARNING line.
- Log the acknowledgment (who: OS username, when, count) at INFO so it appears in the run summary.

## 7. Logging and errors

- `logs/curation_sync.log`, `RotatingFileHandler` (1 MB x 5). Format: `ts | level | run_id | module | message`. `run_id` = short uuid per invocation, also printed in the console summary so a log can be found fast.
- **Default (no flag):** file gets WARNING and above plus exactly two INFO lines per run: start (command, objects, config path) and end (counts, duration, exit code). Console shows only the command's normal output and errors.
- `-v`: INFO. Batch boundaries, job IDs, per-class counts, HTTP status per call.
- `-vv`: DEBUG. Per-column decisions, request URL/params, response status and timing, truncated bodies (first 500 chars). Never headers or tokens; `logging_setup.py` installs a redaction filter that masks anything matching the token value.
- Errors: log the exception with traceback to the file at ERROR; show a one-line human message on console plus the run_id and log path.
- HTTP: retry on 429/5xx and connection errors with exponential backoff and jitter, up to `max_retries`; honor `Retry-After`. 401/403 → exit 3 with "check token" message. 404 on object → exit 3 naming the key we looked up.
- Exit codes: `0` ok, `2` config/validation, `3` Alation/API error, `4` overwrite not acknowledged, `1` unexpected exception.
- Partial failure in `apply`: continue remaining batches, report failed keys at the end, exit 3, and point to the backup file.

## 8. Alation API notes (verify before coding against them)

Claude Code: confirm these against the customer's Alation version docs and with `check`/`-vv` on a real call. Keep every path and field name in one constants block in `alation_client.py` so a fix is a one-line change.

- Auth: OAuth 2.0 client credentials (M2M) via `ALATION_CLIENT_ID` / `ALATION_CLIENT_SECRET`: `POST /oauth/v2/token/` (form-encoded `grant_type=client_credentials`), then `Authorization: Bearer <access_token>`; refresh before `expires_in`, and once on 401. Fallback: static API access token in the `TOKEN` header (`ALATION_API_TOKEN`). Base URL from env. Client secret, API token and access token are all redacted from logs.
- Read: Integration v2 `GET /integration/v2/column/` with `ds_id`, `limit`, `skip` paging, filtered to the source/target schema and object. Confirm whether a server-side filter by `table`/`schema` exists; otherwise filter client-side. If the Integration GET doesn't return descriptions for views, fall back to the catalog REST column endpoint and note it in the README.
- Write: Integration v2 `PATCH /integration/v2/column/?ds_id=<id>` with a JSON array of `{ "key": "<schema>.<object>.<column>", "description": "<text>" }`. Mutations are asynchronous: expect a job id and poll the job endpoint until `succeeded`/`failed`.
- Key format and case: confirm how Redshift keys are cased in this tenant and match exactly what the GET returns; don't construct keys by guessing, derive them from the read response.
- View vs table: both live under the same column endpoint; the parent object type differs. Source (view) is only ever read.

## 9. Stretch (not in MVP unless trivial)

- `--include-table-description`: copy the object-level description too (off by default; a business view description may not suit an ETL table). Stub the flag, raise "not implemented".
- `restore --backup <file>`: write backed-up descriptions back to the target.
- Multiple pairs from a CSV (the scale-out path).

## 10. Testing and acceptance

Unit tests (`pytest`, no network):

- `compare`: each class above, case-insensitive match, ambiguous collision, overrides CSV, empty-vs-whitespace descriptions, identical after CRLF normalization.
- Overwrite gate: wrong count, right count, non-TTY without `--confirm`, `--dry-run` writes nothing.
- Client: pagination, retry on 429/503, 401 mapping, token never appears in captured logs (`caplog`).
- Logging: default run emits only the two INFO lines; `-v` and `-vv` add the expected detail.

Acceptance on the real tenant:

1. `check` passes and shows plausible column counts.
2. `compare` on the approved view/table prints a summary and a short problem list.
3. `apply` with no flags copies only `COPY` items, verifies all, and logs `written == verified`.
4. With a pre-seeded differing target description, `apply` skips it, and `apply --allow-overwrite` refuses without the exact acknowledgment string.
5. Re-running `apply` immediately reports 0 to copy (idempotent).

## 11. Build order for Claude Code

1. Scaffold project, `pyproject.toml`, `.gitignore`, `config.example.toml`, logging setup + tests.
2. `models.py` + `compare.py` + tests (no network needed).
3. `alation_client.py` with `check`, read paging, retries + tests.
4. `cli.py` `check` and `compare` end to end against the tenant. **Stop and review output with Noah.**
5. `apply.py`: backup, overwrite gate, batch PATCH, job polling, verify + tests.
6. README quickstart, ruff clean, final acceptance run.

## 12. PyCharm setup

- Open the folder, create `.venv` (Python 3.11+) as the project interpreter, `pip install -e ".[dev]"`.
- Mark `src` as Sources Root. Set pytest as the default test runner.
- Run configurations: module `curation_sync` with parameters `check`, `compare -v`, `apply --dry-run`. Add env vars `ALATION_BASE_URL` and `ALATION_API_TOKEN` in the config (or an EnvFile pointing at `.env`).
- Add `.idea/` to `.gitignore`.
