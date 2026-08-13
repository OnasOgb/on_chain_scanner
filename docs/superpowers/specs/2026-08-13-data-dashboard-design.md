# Data Dashboard — Design

## Purpose

A minimal, read-only web dashboard that displays the scanner's datasets —
`contracts`, `identities`, `pools`, `tokens`, `cursors` — as browsable
tables with their schemas, running on localhost. It gives a fast way to
inspect real scan results without writing ad-hoc SQL.

## Non-goals

- No authentication (localhost-only, read-only, no sensitive data).
- No write/edit endpoints — the dashboard never mutates the database.
- No new frontend build tooling (no npm, no bundler, no framework).
- No remote/network exposure — binds to `127.0.0.1` only.

## Architecture

A new `src/scanner/dashboard/` subpackage: a small **FastAPI** app
exposing read-only JSON endpoints over the existing `Store`, plus one
static HTML page with vanilla JS that renders them as tables. Launched
via a new `dashboard` CLI subcommand.

`fastapi` and `uvicorn` are imported lazily inside the CLI command,
mirroring the existing optional-import pattern used for `psycopg2` in
`store.py` — the base install stays dependency-light, and a clear error
tells the user to install the `dashboard` extra if the import fails.

The dashboard command deliberately does **not** call `Config.load()`,
because that requires `PUBLIC_RPC`/`QUICKNODE_HTTPS` env vars which are
irrelevant to browsing already-collected data. Instead it resolves
`db_path` directly using the same precedence as `main()`: `--db` flag →
`DATABASE_URL` env var → default `scanner.db`.

## Components

### `src/scanner/store.py` — 4 new generic methods on `Store`

Table names are validated against a fixed allowlist
(`{"contracts", "identities", "pools", "tokens", "cursors"}`) before being
interpolated into SQL, since table identifiers can't be parameterized
with placeholders. This is the only place table names cross into raw
SQL.

- `list_tables() -> list[str]` — returns the allowlist, in the order
  used throughout `docs/data-model.md` (contracts, identities, pools,
  cursors).
- `table_columns(table: str) -> list[tuple[str, str]]` — `(name, type)`
  pairs, via `PRAGMA table_info(table)` on SQLite or a query against
  `information_schema.columns` on Postgres. Introspected live so the
  dashboard never drifts from the real schema.
- `table_row_count(table: str) -> int` — `SELECT COUNT(*)` for the
  given table, used to compute total pages.
- `table_rows(table: str, limit: int, offset: int) -> tuple[list[str], list[tuple]]`
  — `(column_names, rows)` for one page, ordered by the table's primary
  key for stable pagination.

All four raise `ValueError` if `table` isn't in the allowlist.

### `src/scanner/dashboard/app.py`

`create_app(store: Store) -> FastAPI`, with:

- `GET /api/tables` → `[{"name": str, "columns": [{"name": str, "type": str}]}]`
  for all four tables — powers the tab list and schema display.
- `GET /api/tables/{table}/rows?limit=50&offset=0` →
  `{"columns": [...], "rows": [...], "total": int}`. Returns HTTP 404
  (via `HTTPException`) for a table not in the allowlist. `limit` is
  capped at 200 to keep responses small. Optional filters (ignored when
  they do not apply to the table):
  - `q` — case-insensitive substring search over text columns
  - `from_block` / `to_block` — creation proxy on `contracts.first_seen_block`
    or `pools.block_number` (there is no `created_at` timestamp)
  - `label`, `min_score`, `max_score`, `bonding_curve` — identities only
  Default sort is newest-first on block columns (`first_seen_block` /
  `block_number` DESC), score DESC on identities. Optional `sort` (allowlisted
  column) + `order=asc|desc` override that; the response echoes the applied
  `sort`/`order`. Clicking a column header in the UI toggles direction.
- Serves `static/index.html` at `/`.

### `src/scanner/dashboard/static/index.html`

Single page, no build step. Plain HTML/CSS/JS:

- On load, fetches `/api/tables` and renders one tab per table plus a
  schema summary (column name/type) above the row viewer.
- Clicking a tab fetches `/api/tables/{table}/rows?limit=50&offset=0`
  and renders the rows as an HTML `<table>`. Hex addresses/ids are
  shortened; click copies the full value. The table sits in a
  full-width wrapper so the page itself does not force horizontal
  scroll.
- Pools display `factory` (PoolManager), `deployer` (Initialize tx sender),
  token symbol/name, and estimated `created_at`. Historical deployer/token
  fields stay blank until `scanner enrich` catches up.
- Prev/Next buttons adjust `offset` by `limit` and re-fetch; buttons
  disable at the start/end based on `total`, and during in-flight loads.
  The table shows a Loading overlay instead of freezing on the previous
  page; stale responses from rapid clicks are ignored.

### `src/scanner/cli.py`

New `dashboard` subparser:

```
uv run python -m scanner dashboard [--port 8000]
```

- Resolves `db_path` via the existing `--db`/`DATABASE_URL`/default
  precedence (already parsed at the top-level `parser`), without
  calling `Config.load()`.
- Opens a `Store`, calls `create_schema()` (idempotent, matches
  `backfill`/`calibrate` behavior), builds the FastAPI app via
  `create_app(store)`, and runs it with `uvicorn.run(app, host="127.0.0.1", port=args.port)`.
- If `fastapi`/`uvicorn` aren't installed, catch the `ImportError` and
  print a message pointing at `uv pip install -e '.[dashboard]'`
  (mirroring the `psycopg2` error message style in `store.py`).

### `pyproject.toml`

New optional dependency group:

```toml
[project.optional-dependencies]
dashboard = ["fastapi>=0.110", "uvicorn>=0.30"]
```

## Data flow

```
browser → GET /            → index.html served
browser → GET /api/tables  → tabs + schema rendered
click tab → GET /api/tables/{t}/rows?limit=50&offset=0
          → HTML table rendered, Prev/Next wired to offset math
```

Read-only throughout; no endpoint accepts a body or mutates state.

## Error handling

- Unknown table name in URL → FastAPI 404 with a JSON error body.
- Underlying DB connection errors (e.g. Postgres unreachable) surface
  as FastAPI's default 500 — acceptable for a local dev tool, no
  custom handling needed.
- Missing `fastapi`/`uvicorn` at `dashboard` command invocation →
  clear stderr message + non-zero exit, not a stack trace.

## Testing

- `tests/test_store.py` (extend) — unit tests for `list_tables`,
  `table_columns`, `table_row_count`, `table_rows` against a temp
  SQLite `Store`, including the `ValueError` on an unknown table name.
- `tests/dashboard/test_app.py` (new) — FastAPI `TestClient` tests:
  - `GET /api/tables` returns all four tables with expected columns.
  - `GET /api/tables/contracts/rows` returns seeded rows, respects
    `limit`/`offset`.
  - `GET /api/tables/nope/rows` returns 404.

## Manual verification

After implementation: run `uv run python -m scanner dashboard` against
the existing `scanner.db`, open `http://127.0.0.1:8000`, confirm all
four tables show correct schemas and real row data, and that
pagination works on a table with more than one page of rows.
