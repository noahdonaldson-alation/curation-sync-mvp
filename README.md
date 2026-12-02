# curation-sync-mvp

A small Python CLI that copies curated **column descriptions** from an Alation view (`vw_<name>`) to its mapped table (`t_<name>`), using the Alation Integration v2 API.

- **Exact copy only.** Descriptions, including their HTML, are copied byte for byte. There are no AI/LLM calls and no rewriting.
- **Safe by default.** It fills empty target descriptions only. Overwriting needs an explicit, count-checked confirmation, and every write is backed up and verified.
- **Variable driven.** Every tenant-specific value comes from env files and config, so switching between lab and other tenants means swapping files, not editing code.

`SPEC.md` is the design source of truth.

**Status (2026-12-02):** MVP build steps 1–5 are complete, and all five acceptance checks pass against the lab tenant, including real writes. Titles, custom fields and `restore` are post-MVP (see [Roadmap](#roadmap)).

---

## Quickstart

```bash
# 1. Install (Python 3.11+)
uv venv --python 3.12 .venv                      # or: python3.12 -m venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"

# 2. Create an environment called "lab"
cp .env.example .env.lab                         # base URL + OAuth client id/secret
cp config.example.toml config.lab.toml           # data source id, schemas, view name

# 3. Behind Zscaler (Alation laptops): give Python the corporate root CA
scripts/make_ca_bundle.sh                        # then add ALATION_VERIFY_SSL=... to .env.lab

# 4. Run: read-only first, then preview, then write
.venv/bin/python -m curation_sync check   --env lab
.venv/bin/python -m curation_sync compare --env lab -v
.venv/bin/python -m curation_sync apply   --env lab --dry-run
.venv/bin/python -m curation_sync apply   --env lab
```

Minimal `config.lab.toml` for the lab (the table name is derived from the view name):

```toml
[source]
ds_id = 109
schema = "ALATION_EDW.ND_INSUR_CURATION"
object = "VW_MEMBER_CLAIMS"

[target]
ds_id = 109
schema = "ALATION_EDW.ND_INSUR_CURATION"
object = ""                    # derived: T_MEMBER_CLAIMS

[mapping]
source_prefix = "vw_"
target_prefix = "t_"
```

Copy schema and object names exactly as they appear on the Alation object pages. The `ds_id` is the number in the data source's URL (`…/data/<ds_id>/`).

---

## Commands

Each run takes **one** command: `check`, `compare` or `apply`.

| Command | Writes? | What it does |
|---|---|---|
| `check` | no | Confirms the tenant is reachable, authenticates, resolves both objects, and prints the column counts and how many columns have descriptions. Run this first on any new environment. |
| `compare` | no | Builds the plan and prints source/target counts, a summary line and the **problem list**. |
| `apply` | yes | Runs a fresh compare, then the overwrite gate, backup, write, job polling and verify. |
| `apply --dry-run` | no | Runs the same steps through the overwrite gate and shows what would be written. Writes nothing, not even a backup. |

Global flags: `--env NAME`, `--config PATH`, `-v` (INFO), `-vv` (DEBUG), `--log-file PATH`.
`apply` flags: `--allow-overwrite`, `--confirm "OVERWRITE N"`, `--dry-run`. `--include-table-description` is reserved and not implemented.

### How columns are classified

Columns are matched by name, ignoring case, or by `overrides_csv` for renamed columns.

| Class | Meaning | Written by `apply`? | Shown by default? |
|---|---|---|---|
| `COPY` | View has a description; the table's is empty | **yes** | count only (`-v` lists them) |
| `IDENTICAL` | Same text (ignoring line-ending differences only) | no | count only (`-v` lists them) |
| `OVERWRITE` | Both have text, and it differs | only with `--allow-overwrite` + confirmation | problem |
| `SOURCE_EMPTY` | The view column has no description | no | problem |
| `NO_TARGET` | View column with no matching table column (e.g. a derived column) | no | problem |
| `TARGET_ONLY` | Table column not exposed in the view | no | problem |
| `AMBIGUOUS` | Columns differ only by case, or two view columns map to one table column | no | problem |

When an `OVERWRITE` differs only in HTML or formatting, its line says **"same visible text, HTML/formatting differs"**. This happens with text pasted into Alation's editor from a web page. The note is only a hint for the reviewer: the item is still an `OVERWRITE` and is never written automatically.

### Exit codes

| Code | Meaning |
|---|---|
| `0` | OK. Problems listed by `compare` are information, not failure. |
| `1` | Unexpected error (see the log) |
| `2` | Config or validation error. The message names the bad key or file. |
| `3` | Alation/API error, or a partial failure in `apply`. The message names the backup file. |
| `4` | Overwrite not acknowledged. Nothing was written. |

---

## apply and overwrite protection

```bash
apply --env lab --dry-run                                   # preview; still enforces the gate
apply --env lab                                             # COPY only; overwrites skipped
apply --env lab --allow-overwrite                           # interactive: type OVERWRITE <n>
apply --env lab --allow-overwrite --confirm "OVERWRITE 1"   # non-interactive (no TTY)
```

Steps, in order:

1. A **fresh compare.** The plan is never reused from an earlier run.
2. The **overwrite gate.** This applies only with `--allow-overwrite`. It shows the full, untruncated old and new text for every overwrite and accepts only the exact string `OVERWRITE <n>`, where `<n>` is the *current* count. Anything else aborts with exit 4 and nothing written: wrong case, extra spaces, a stale count, pressing Enter, Ctrl-C, or no TTY without `--confirm`. The OS username, time and count of the acknowledgment go into the run summary.
3. A **backup** of every target column's current description, written to `backups/<run_id>_<schema>.<object>.json` before any write.
4. A **write** in batches of `batch_size`, via `PATCH /integration/v2/column/`.
5. **Job polling** until each async job reports `successful` or `failed`. A failed batch is recorded and the remaining batches continue.
6. A **verify** step that re-reads the table and checks every written value byte for byte against the view.

The output ends with `Written: N   Verified: N   Failed: N`. Any failure exits 3 and names the backup file.

Safety rules, checked again just before sending, whatever the plan says:
- only `COPY` items are written, plus `OVERWRITE` items when acknowledged;
- empty or whitespace-only text is never written;
- nothing is written outside the target object, and nothing to the source view, which is only ever read.

Re-running `apply` straight after a successful run reports **0 to copy**.

---

## Configuration

### Environments

An environment is a pair of local, **gitignored** files:

| File | Holds |
|---|---|
| `.env.<name>` | `ALATION_BASE_URL`, credentials, optional `ALATION_VERIFY_SSL` |
| `config.<name>.toml` | source/target objects, mapping and run settings |

- Select one with `--env <name>` or `CURATION_SYNC_ENV=<name>`. Without a name, `.env` and `config.toml` are used.
- Precedence, lowest to highest: defaults, then the config TOML, then the `.env` file, then real environment variables, then CLI flags.
- Any config key can be overridden as `CURATION_SYNC__<SECTION>__<KEY>`, e.g. `CURATION_SYNC__RUN__BATCH_SIZE=50`.
- `--config PATH` or `CURATION_SYNC_CONFIG` picks a specific config file.
- If you name an environment and its `.env.<name>` is missing, the run fails (exit 2). It never silently uses credentials from your shell.
- Every report starts with `Environment: <name>   <base URL>`.

### Authentication

| Variables | Mode |
|---|---|
| `ALATION_CLIENT_ID` + `ALATION_CLIENT_SECRET` | **OAuth 2.0 client credentials (M2M), preferred.** The bearer token is refreshed 60 seconds before it expires, and once after a 401. |
| `ALATION_API_TOKEN` | Static API access token. Used only when the client ID and secret are not set. |

`check` prints `Auth: OK (oauth)` or `Auth: OK (token)`. Secrets and access tokens are masked in every log line, and the token endpoint's response is never logged.

### Object naming convention

`[mapping] source_prefix = "vw_"` and `target_prefix = "t_"` mean:
- a blank `target.object` is derived from the view name (`VW_MEMBER_CLAIMS` becomes `T_MEMBER_CLAIMS`, keeping the prefix's case);
- an explicit `target.object` that doesn't match the derived name fails with exit 2, whether it was set in the file or by env var;
- the view name must start with `source_prefix`.

Set both prefixes to `""` to map objects explicitly. The convention applies to object names only; columns still match by name.

### Config keys

| Key | Default | Notes |
|---|---|---|
| `source.ds_id` / `schema` / `object` | required | The view. It is only ever read. |
| `target.ds_id` / `schema` / `object` | required (`object` may be blank with prefixes) | The table. |
| `mapping.match` | `"name"` | Only name matching is supported. |
| `mapping.overrides_csv` | `""` | Path (relative to the config file) to a `source_column,target_column` CSV of renamed columns. |
| `mapping.source_prefix` / `target_prefix` | `""` | Object naming convention (above). |
| `run.batch_size` | `200` | Columns per PATCH. |
| `run.max_retries` | `4` | Retries on 429/5xx and connection errors, with backoff and `Retry-After`. |
| `run.timeout_seconds` | `30` | Per HTTP request. |
| `run.page_size` | `500` | Page size for GET reads. |
| `run.job_poll_seconds` | `2` | How often an async write job is polled. |
| `run.job_timeout_seconds` | `300` | How long to wait for a job before giving up. |
| `run.log_file` | `logs/curation_sync.log` | Relative to the config file. |
| `run.backup_dir` | `backups` | Relative to the config file. |

---

## Logs and backups

- **Log file:** `logs/curation_sync.log`, rotated at 1 MB with 5 kept. Each line is `ts | level | run_id | module | message`. The `run_id` is also printed at the end of every run, so you can find its lines quickly.
- **Default (quiet):** the file gets WARNING and above, plus one start and one end line per run. The end line carries the counts, duration, exit code, backup path and any overwrite acknowledgment.
- **`-v`:** adds INFO detail: each HTTP call and its status, batches, job IDs and per-class counts. **`-vv`:** adds DEBUG detail: request parameters, per-column decisions and the first 500 characters of each response body.
- **Backups:** `backups/<run_id>_<schema>.<object>.json` holds every target column's `key`, `name`, `id` and previous `description`, plus the environment and base URL. `restore` isn't built yet, so for now copy a value from the backup back into the Alation UI by hand.

---

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `TLS certificate verification failed … Zscaler` | Zscaler inspects TLS, and Python's `certifi` doesn't trust its root. Run `scripts/make_ca_bundle.sh` and set `ALATION_VERIFY_SSL=<path>` in `.env.<name>`. Keep verification on; don't use `false`. |
| `OAuth token request -> HTTP 400/401` | Wrong `ALATION_CLIENT_ID` or `ALATION_CLIENT_SECRET` for that environment. |
| `source.ds_id must be an integer >= 1, got 0` | `config.<name>.toml` still has the example placeholders. |
| `target.object '…' does not follow the naming convention` | The table name doesn't match `t_<view base name>`. Fix it, leave it blank, or clear both prefixes. |
| `object not found in Alation: <ds>.<schema>.<object>` | The name or schema doesn't match the Alation page exactly (Snowflake schemas are `DB.SCHEMA`). |
| `column PATCH needs Alation 2025.3 or newer` | The tenant is older than 2025.3, so `apply` can't write. `check`, `compare` and `--dry-run` still work. |
| `unrecognized arguments: compare` | Two commands in one run. Run `check` and `compare` separately. |
| An `OVERWRITE` you didn't expect, marked "same visible text" | Text was pasted into Alation's editor with formatting. Paste as plain text (Cmd+Shift+V), or acknowledge the overwrite. |

---

## Lab test data

Seed the view and table in the Alation UI so every class appears in `compare -v`:

| Case | View column | Table column | Expected |
|---|---|---|---|
| Fill empty | described | empty | `COPY` |
| Already in sync | described | same text | `IDENTICAL` |
| Conflict | described | different text | `OVERWRITE` |
| Formatting only | `<p>text</p>` | same text pasted from a web page | `OVERWRITE` with "same visible text" |
| Nothing to copy | empty | anything | `SOURCE_EMPTY` |
| Derived in view | e.g. `NAME` built from two table columns | absent | `NO_TARGET` |
| Not exposed | absent | e.g. `FIRST_NAME`, `LAST_NAME` | `TARGET_ONLY` |
| Renamed | `MBR_ID` | `MEMBER_ID`, plus a row in `overrides_csv` | `COPY` via override |

`AMBIGUOUS` needs quoted mixed-case identifiers in Snowflake. The unit tests cover it.

Safety checks that need no seeding:
- `CURATION_SYNC__TARGET__OBJECT=T_WRONG … check --env lab` should exit 2 and name the expected table.
- `CURATION_SYNC__RUN__PAGE_SIZE=2 … compare --env lab` should give the same result as normal, read over several pages.
- `apply --env lab --allow-overwrite </dev/null` should exit 4 and write nothing.

---

## Development

```bash
.venv/bin/pytest            # 181 tests, no network (HTTP is mocked with `responses`)
.venv/bin/ruff check .
```

| Path | Role |
|---|---|
| `src/curation_sync/cli.py` | argparse, exit codes, wiring |
| `src/curation_sync/config.py` | env/config loading, validation, naming convention, auth mode |
| `src/curation_sync/alation_client.py` | HTTP, OAuth/token auth, retries, paging, PATCH, job polling. **All API paths and field names are in its constants block.** |
| `src/curation_sync/compare.py` | Pure classification (no I/O) |
| `src/curation_sync/apply.py` | Overwrite gate, safety checks, backup, batches, verify |
| `src/curation_sync/report.py` | Console output |
| `src/curation_sync/logging_setup.py` | Log levels, run ID, secret redaction |
| `scripts/make_ca_bundle.sh` | Builds a certifi + Zscaler CA bundle |

### PyCharm

1. Open `~/Projects/curation-sync-mvp` and set `.venv` as the project interpreter.
2. Mark `src` as Sources Root, and set pytest as the default test runner.
3. Add Run configurations: module `curation_sync`, working directory = the project root, with parameters `check --env lab`, `compare --env lab -v` and `apply --env lab --dry-run`. Credentials come from `.env.lab`, so no env vars are needed in the run config.

Interactive overwrite prompts need a real terminal. In a PyCharm run config, either enable "Emulate terminal in output console" or use `--confirm "OVERWRITE N"`.

---

## Behavior decisions

- **Whitespace-only descriptions count as empty.** A whitespace-only view column is `SOURCE_EMPTY`; a whitespace-only table column is `COPY`. Text is never trimmed when written.
- **Only line endings are normalized** when comparing (CRLF/CR to LF). Any other difference, including trailing spaces or HTML attributes, is a real difference.
- **Formatting-only differences stay `OVERWRITE`** and get a reviewer note. See [How columns are classified](#how-columns-are-classified).
- **HTML-only "empty" values** such as `<p></p>` count as non-empty. The lab returns `""` for blank descriptions, so this hasn't come up.
- **Derived view columns aren't guessed.** A view column built from several table columns is `NO_TARGET`, and its source columns are `TARGET_ONLY`. Don't use `overrides_csv` for this; overrides are for renames, where the meaning is the same.
- **Conflicting matches write nothing.** If an override and a name match point two view columns at the same table column, both are `AMBIGUOUS`.

---

## API notes

All paths and field names live in one constants block at the top of `src/curation_sync/alation_client.py`, so a fix is a one-line change. Everything below was **confirmed on the lab** (north-central-ds, data source 109) on 2026-12-02.

| Call | Detail | If it's wrong |
|---|---|---|
| OAuth | `POST /oauth/v2/token/`, form-encoded `grant_type=client_credentials`, `client_id`, `client_secret`. Returns `access_token` and `expires_in`. Calls then send `Authorization: Bearer <token>`. | "OAuth token request -> HTTP 400/401", exit 3 |
| API token | Header `TOKEN: <token>` | 401/403, exit 3 |
| Find object | `GET /integration/v2/table/?ds_id&schema_name&name&limit&skip`. This returns views too. | "object not found", exit 3 |
| Read columns | `GET /integration/v2/column/?ds_id&table_id&limit&skip`. `table_id` is honored server-side. | WARNING, then filtered client-side |
| Write | `PATCH /integration/v2/column/?ds_id=<id>`, body `[{key, description}]`, returns `202 {"job_id": N}`. **Needs Alation 2025.3+.** | 405 message, exit 3 |
| Job | `GET /api/v1/bulk_metadata/job/?id=N`; `status` becomes `successful` or `failed`. | timeout message, or keys reported failed |
| Keys | Used exactly as returned, e.g. `109.DB.SCHEMA.TABLE.COLUMN`, and never constructed | n/a |

### Lab findings

- **The view reports `table_type: "TABLE"`, not `"VIEW"`.** Nothing relies on `table_type`. Protection comes from the naming rule and the config.
- Snowflake schema names are `DB.SCHEMA` and are passed whole as `schema_name`.
- Descriptions are **HTML** and are stored exactly as PATCHed (verified byte for byte). Blank descriptions come back as `""`.
- Columns also carry `title` and `custom_fields`, which the post-MVP work will use.
- An async write job took **about 46 seconds** for 3 columns. The 300-second default timeout leaves room, but keep an eye on it for large batches.

### Acceptance (SPEC §10), all on the lab

| # | Check | Result |
|---|---|---|
| 1 | `check` passes with plausible counts | 7 view and 8 table columns |
| 2 | `compare` prints a summary and a short problem list | every class except `AMBIGUOUS` seen |
| 3 | `apply` copies only `COPY` items and `written == verified` | run `99ac11a2`, job 36481: 3/3 |
| 4 | A seeded overwrite is skipped, and `--allow-overwrite` refuses without the exact text | skipped; refused with exit 4. Then confirmed with `OVERWRITE 1` (run `78fc7de9`, job 36483): 1/1, old HTML kept in that run's backup |
| 5 | An immediate re-run reports 0 to copy | done |

---

## Roadmap

Not in the MVP, in rough priority order:

1. **`restore --backup <file>`** writes a backup's descriptions back to the target. The backups already hold everything needed.
2. **Titles and custom fields.** These are already in the API responses; they would be classified and written per field, using the same gate.
3. **`--include-table-description`** for the object-level description. The flag exists but stops with an error.
4. **Multiple view/table pairs from a CSV**, the path to scaling out.
