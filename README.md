# curation-sync-mvp

Copies curated **column descriptions** from an Alation view (the "mirror view") to its mapped table, via the Alation Integration v2 API. Exact copy only, fill-empty by default, quiet logs. `SPEC.md` is the source of truth.

**Status:** build steps 1–4 done (`check` and `compare`). `apply` is a stub until after the step-4 review. Titles and custom fields are out of scope for the MVP.

## Environments (everything is variable driven)

Nothing tenant-specific is in code. An environment is a pair of local, gitignored files:

| File | Holds |
|---|---|
| `.env.<name>` | `ALATION_BASE_URL`, credentials (below), optional `ALATION_VERIFY_SSL` |
| `config.<name>.toml` | source/target `ds_id`, schema and object, plus mapping and run settings |

Select one with `--env <name>` or `CURATION_SYNC_ENV=<name>`. Precedence, lowest to highest: defaults, then the config TOML, then the `.env` file, then real environment variables, then CLI flags.

- Any config key can be overridden with `CURATION_SYNC__<SECTION>__<KEY>`, for example `CURATION_SYNC__TARGET__OBJECT=other_table`.
- `CURATION_SYNC_CONFIG=path.toml` or `--config` points at a specific config file.
- If `--env lab` is given and `.env.lab` is missing, the run fails (exit 2). It never falls back to whatever is in your shell.
- Every console report starts with `Environment: <name>   <base URL>`, so you can always see which tenant you are hitting.

### Authentication

- **OAuth 2.0 client credentials (M2M), preferred:** set `ALATION_CLIENT_ID` and `ALATION_CLIENT_SECRET`. The tool gets a bearer token from `/oauth/v2/token/` and refreshes it 60 seconds before it expires. On a 401 it fetches a new token and retries once.
- **API access token:** set `ALATION_API_TOKEN`. It is used only when the client ID and secret are not set.
- `check` prints `Auth: OK (oauth)` or `Auth: OK (token)`, and the start log line records `auth=...`.
- The client secret, API token and OAuth access token are masked in all logs. The token endpoint's response body is never logged.

### Object naming convention

The view is `vw_<name>` and its table is `t_<name>`. This is configured, not hard-coded:

```toml
[mapping]
source_prefix = "vw_"
target_prefix = "t_"
```

- Leave `target.object` blank and it is derived: `vw_member_summary` becomes `t_member_summary`.
- If you set `target.object` (in the file or by env var) and it doesn't match the derived name, the run fails (exit 2). The prefix comparison ignores case.
- The source must start with `source_prefix`.
- Set both prefixes to `""` to turn the convention off and map objects explicitly.

## Quickstart (lab)

```bash
uv venv --python 3.12 .venv            # or: python3.12 -m venv .venv
uv pip install --python .venv/bin/python -e ".[dev]"
cp .env.example .env.lab               # fill in lab URL + token
cp config.example.toml config.lab.toml # fill in lab ds_ids / schemas / objects
.venv/bin/python -m curation_sync check --env lab
.venv/bin/python -m curation_sync compare --env lab -v
```

Exit codes: `0` ok, `1` unexpected, `2` config, `3` Alation/API, `4` overwrite not acknowledged.

## Lab setup: seed data that exercises every class

In the lab data source, create a view `vw_member_summary` and a table `t_member_summary`, following the naming convention. Give them columns that cover each case, and seed the descriptions in the Alation UI:

| Column | View description | Table description | Expected class |
|---|---|---|---|
| `member_id` | "Member identifier" | empty | COPY |
| `plan_code` | "Plan code" | "Plan code" | IDENTICAL |
| `status` | "Current status" | "old text" | OVERWRITE |
| `notes` | empty | anything | SOURCE_EMPTY |
| `load_ts` | "Load time" | column not in table | NO_TARGET |
| `etl_batch_id` | not in view | any | TARGET_ONLY |
| `mbr_nm` → `member_name` | "Member name" | empty | COPY via `overrides_csv` |

AMBIGUOUS usually can't be reproduced on case-insensitive databases. The unit tests cover it instead.

To check the naming guard against the lab, without any API call:

- Set `target.object = "t_wrong"`, or run with `CURATION_SYNC__TARGET__OBJECT=t_wrong`. `check` should exit 2 and name the expected `t_member_summary`.
- Set `source.object = "member_summary"` (no `vw_`). `check` should exit 2.

## PyCharm

1. Open `~/Projects/curation-sync-mvp`.
2. Set `.venv` as the project interpreter.
3. Mark `src` as Sources Root, and set pytest as the default test runner.
4. Add Run configurations: module `curation_sync`, working directory = the project root, with parameters `check --env lab`, `compare --env lab -v`, and later `apply --env lab --dry-run`. Secrets come from `.env.lab`, so the run configs need no env vars.

## Development

```bash
.venv/bin/pytest
.venv/bin/ruff check .
```

## Design decisions to confirm at the step-4 review

- **Whitespace-only descriptions count as empty.** A whitespace-only source is `SOURCE_EMPTY`; a whitespace-only target is `COPY`. Text is never trimmed when written.
- **HTML-only "empty" values** such as `<p></p>` are treated as non-empty. The lab returns `""` for blank descriptions, so this hasn't come up.
- If a source column has an override that collides with a plain name match on the same target, both source columns are marked `AMBIGUOUS`. Nothing is written for either.

## API notes

All paths and field names live in one constants block at the top of `src/curation_sync/alation_client.py`. **Verified against the lab (north-central-ds, ds 109) on 2026-12-02 with `check -vv`.** No constants needed changing.

| Assumption | Where it shows if wrong |
|---|---|
| OAuth: `POST /oauth/v2/token/` (form: `grant_type=client_credentials`, `client_id`, `client_secret`) returns `access_token` and `expires_in`; API calls send `Authorization: Bearer <token>`. Confirmed in Alation docs, not yet on the lab | "OAuth token request -> HTTP 400/401", exit 3 |
| Token mode: header `TOKEN: <api access token>` | 401/403, exit 3 |
| `GET /integration/v2/table/?ds_id&schema_name&name&limit&skip` returns views as well as tables, as a JSON list | `object not found`, or "expected a JSON list" |
| Table rows have `id`, `key` (`<ds_id>.<schema>.<name>`), `name`, `table_type`; `schema_name` optional (otherwise derived from `key`) | "unexpected table response shape" |
| `GET /integration/v2/column/?ds_id&table_id&limit&skip` filters by table server-side | WARNING "ignored table_id filter" (still works, client-side filter) |
| Column rows have `key`, `name`, `description`, `table_id` | "column row has no 'key'" |
| `skip` paging advances | "paging is not advancing" |
| Column keys are used exactly as returned; never constructed | n/a |

### Lab findings (2026-12-02)

- OAuth client credentials work as documented.
- `/integration/v2/table/` resolves both objects. Rows include `id`, `name`, `key`, `ds_id`, `schema_name`, `table_type`, `title`, `description`.
- **The view `VW_MEMBER_CLAIMS` reports `table_type: "TABLE"`, not `"VIEW"`.** Nothing in the tool relies on `table_type`, so this is display only. Safety comes from the `vw_`/`t_` naming rule and the source/target config, never from `table_type`.
- Schema names are Snowflake `DB.SCHEMA` (for example `ALATION_EDW.ND_INSUR_CURATION`). They are passed whole as `schema_name`, and keys look like `109.DB.SCHEMA.TABLE.COLUMN`.
- `/integration/v2/column/` honors `table_id` (no client-side filtering was needed). Rows include `key`, `name`, `title`, `description`, `column_type`, `custom_fields`.
- Descriptions are **HTML** (for example `<p>…<strong>…</strong></p>`) and are copied byte-for-byte. Blank descriptions come back as `""`, not `<p></p>`.
- Columns also carry `title` and `custom_fields`, which are where the planned post-MVP sync would read and write.

### Network: Zscaler TLS inspection

Python verifies TLS against `certifi`, which doesn't trust the Zscaler root that macOS does. To fix it:

1. Run `scripts/make_ca_bundle.sh`. It writes `certs/ca-bundle.pem` (gitignored), containing certifi's roots plus the Zscaler root exported from the keychain.
2. Set `ALATION_VERIFY_SSL` to that path in `.env.<name>`.

Verification stays on. Don't use `ALATION_VERIFY_SSL=false`. If TLS verification fails, the tool now stops right away with this hint instead of retrying.
