# Data Dashboard Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a minimal, read-only FastAPI + vanilla-JS dashboard that browses the scanner's four datasets (`contracts`, `identities`, `pools`, `cursors`) with schema and paginated row data, served on localhost via a new `dashboard` CLI subcommand.

**Architecture:** Generic table introspection lands in `Store` (SQLite/Postgres already abstracted there). A small FastAPI app in a new `scanner.dashboard` package exposes that introspection as two JSON endpoints and serves one static HTML/JS page. `scanner.cli` gains a `dashboard` subcommand that resolves the DB path the same way the rest of the CLI does, but skips `Config.load()` since RPC credentials aren't needed to browse data.

**Tech Stack:** Python 3.14, FastAPI, uvicorn, pytest, FastAPI's `TestClient` (backed by the already-present `httpx` dependency). No frontend build tooling — plain HTML/CSS/JS.

**Spec:** `docs/superpowers/specs/2026-08-13-data-dashboard-design.md`

## Global Constraints

- `fastapi>=0.110`, `uvicorn>=0.30` — exact version floors from the spec.
- No new frontend build tooling: no npm, no bundler, no JS framework.
- Dashboard binds to `127.0.0.1` only — never `0.0.0.0`.
- Every dashboard endpoint is read-only; no endpoint accepts a body or mutates state.
- Table names crossing into raw SQL must first be validated against the fixed allowlist `("contracts", "identities", "pools", "cursors")`.
- `fastapi`/`uvicorn` are imported lazily (inside functions, not at module top-level) so the base install stays dependency-light, mirroring the existing `psycopg2` pattern in `store.py`.

---

### Task 1: Store introspection methods

**Files:**
- Modify: `src/scanner/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: existing `Store.__init__`, `Store._execute`, `Store._is_postgres`, `Store._conn` (all already in `store.py`).
- Produces (for Tasks 2-5):
  - `KNOWN_TABLES: tuple[str, ...]` = `("contracts", "identities", "pools", "cursors")`, module-level in `store.py`.
  - `Store.list_tables(self) -> list[str]`
  - `Store.table_columns(self, table: str) -> list[tuple[str, str]]` — `(name, type)` pairs; raises `ValueError` if `table not in KNOWN_TABLES`.
  - `Store.table_row_count(self, table: str) -> int` — raises `ValueError` on unknown table.
  - `Store.table_rows(self, table: str, limit: int, offset: int) -> tuple[list[str], list[tuple]]` — returns `(column_names, rows)`; raises `ValueError` on unknown table.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_store.py` (uses the existing `store` fixture and `IDENT`/`OTHER` constants already defined at the top of that file):

```python
def test_list_tables_returns_all_known_tables(store):
    assert store.list_tables() == ["contracts", "identities", "pools", "cursors"]


def test_table_columns_returns_name_and_type_pairs(store):
    columns = store.table_columns("contracts")
    names = [name for name, _ in columns]
    assert names == ["address", "length", "digest", "first_seen_block"]


def test_table_columns_rejects_unknown_table(store):
    with pytest.raises(ValueError):
        store.table_columns("secrets")


def test_table_row_count_reflects_inserts(store):
    assert store.table_row_count("contracts") == 0
    store.record_contract("0xaaa", IDENT, 100)
    assert store.table_row_count("contracts") == 1


def test_table_row_count_rejects_unknown_table(store):
    with pytest.raises(ValueError):
        store.table_row_count("secrets")


def test_table_rows_returns_columns_and_data(store):
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", OTHER, 101)
    columns, rows = store.table_rows("contracts", limit=10, offset=0)
    assert columns == ["address", "length", "digest", "first_seen_block"]
    assert len(rows) == 2


def test_table_rows_respects_limit_and_offset(store):
    for i in range(5):
        store.record_contract(f"0x{i:040x}", IDENT, i)
    _, page1 = store.table_rows("contracts", limit=2, offset=0)
    _, page2 = store.table_rows("contracts", limit=2, offset=2)
    assert len(page1) == 2
    assert len(page2) == 2
    assert page1 != page2


def test_table_rows_rejects_unknown_table(store):
    with pytest.raises(ValueError):
        store.table_rows("secrets", limit=10, offset=0)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_store.py -k "list_tables or table_columns or table_row_count or table_rows" -v`
Expected: FAIL with `AttributeError: 'Store' object has no attribute 'list_tables'` (and similar for the other three methods).

- [ ] **Step 3: Implement the introspection methods**

In `src/scanner/store.py`, add the constant right after the `SCHEMA` string (before `class Store:`):

```python
KNOWN_TABLES = ("contracts", "identities", "pools", "cursors")
```

Add these methods to `Store`, after `identity_stats` (the last method in the class):

```python
    # --- generic introspection (dashboard) --------------------------------

    def _check_known_table(self, table: str) -> None:
        if table not in KNOWN_TABLES:
            raise ValueError(f"unknown table: {table!r}")

    def list_tables(self) -> list[str]:
        return list(KNOWN_TABLES)

    def table_columns(self, table: str) -> list[tuple[str, str]]:
        self._check_known_table(table)
        if self._is_postgres:
            cursor = self._conn.cursor()
            cursor.execute(
                "SELECT column_name, data_type FROM information_schema.columns "
                "WHERE table_name = %s ORDER BY ordinal_position",
                (table,),
            )
            rows = cursor.fetchall()
            cursor.close()
            return [(name, dtype) for name, dtype in rows]
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [(row[1], row[2]) for row in rows]

    def table_row_count(self, table: str) -> int:
        self._check_known_table(table)
        rows = self._execute(f"SELECT COUNT(*) FROM {table}")
        return rows[0][0]

    def table_rows(self, table: str, limit: int, offset: int) -> tuple[list[str], list[tuple]]:
        self._check_known_table(table)
        columns = [name for name, _ in self.table_columns(table)]
        order_by = ", ".join(columns)
        rows = self._execute(
            f"SELECT * FROM {table} ORDER BY {order_by} LIMIT ? OFFSET ?",
            (limit, offset),
        )
        return columns, [tuple(row) for row in rows]
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_store.py -v`
Expected: PASS (all tests in the file, including the pre-existing ones).

- [ ] **Step 5: Commit**

```bash
git add src/scanner/store.py tests/test_store.py
git commit -m "feat(store): add generic table introspection for the dashboard"
```

---

### Task 2: Dashboard app skeleton + `/api/tables` endpoint

**Files:**
- Modify: `pyproject.toml`
- Create: `src/scanner/dashboard/__init__.py`
- Create: `src/scanner/dashboard/app.py`
- Test: `tests/dashboard/__init__.py`
- Test: `tests/dashboard/test_app.py`

**Interfaces:**
- Consumes: `Store.list_tables()`, `Store.table_columns(table)` from Task 1.
- Produces (for Tasks 3-5): `scanner.dashboard.app.create_app(store: Store) -> FastAPI`, with route `GET /api/tables` returning `list[{"name": str, "columns": [{"name": str, "type": str}]}]`.

- [ ] **Step 1: Add fastapi to the dev and dashboard dependency groups**

In `pyproject.toml`, change:

```toml
[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.24"]
```

to:

```toml
[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.24", "fastapi>=0.110"]
dashboard = ["fastapi>=0.110", "uvicorn>=0.30"]
```

Run: `uv sync --extra dev --extra dashboard`
Expected: `fastapi` and `uvicorn` install successfully; `uv.lock` updates.

- [ ] **Step 2: Write the failing test**

Create `tests/dashboard/__init__.py` (empty file, matches the existing `tests/classifier/__init__.py`-style package markers).

Create `tests/dashboard/test_app.py`:

```python
import pytest
from fastapi.testclient import TestClient

from scanner.dashboard.app import create_app
from scanner.store import Store


@pytest.fixture
def client(tmp_path):
    store = Store(tmp_path / "test.db")
    store.create_schema()
    with TestClient(create_app(store)) as c:
        yield c
    store.close()


def test_list_tables_returns_all_four_with_columns(client):
    resp = client.get("/api/tables")
    assert resp.status_code == 200
    data = resp.json()
    assert [t["name"] for t in data] == ["contracts", "identities", "pools", "cursors"]
    contracts = next(t for t in data if t["name"] == "contracts")
    assert [col["name"] for col in contracts["columns"]] == [
        "address", "length", "digest", "first_seen_block",
    ]
```

- [ ] **Step 3: Run test to verify it fails**

Run: `uv run pytest tests/dashboard/test_app.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'scanner.dashboard'`.

- [ ] **Step 4: Implement the app skeleton**

Create `src/scanner/dashboard/__init__.py` (empty).

Create `src/scanner/dashboard/app.py`:

```python
"""FastAPI app exposing read-only dataset browsing for the dashboard."""

from __future__ import annotations

from fastapi import FastAPI

from scanner.store import Store


def create_app(store: Store) -> FastAPI:
    app = FastAPI()

    @app.get("/api/tables")
    def list_tables() -> list[dict]:
        return [
            {
                "name": table,
                "columns": [
                    {"name": name, "type": dtype}
                    for name, dtype in store.table_columns(table)
                ],
            }
            for table in store.list_tables()
        ]

    return app
```

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest tests/dashboard/test_app.py -v`
Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock src/scanner/dashboard/__init__.py src/scanner/dashboard/app.py tests/dashboard/__init__.py tests/dashboard/test_app.py
git commit -m "feat(dashboard): add FastAPI app with /api/tables endpoint"
```

---

### Task 3: `/api/tables/{table}/rows` endpoint

**Files:**
- Modify: `src/scanner/dashboard/app.py`
- Test: `tests/dashboard/test_app.py`

**Interfaces:**
- Consumes: `Store.table_rows(table, limit, offset)`, `Store.table_row_count(table)` from Task 1; `create_app` from Task 2.
- Produces (for Task 4): route `GET /api/tables/{table}/rows?limit=&offset=` returning `{"columns": list[str], "rows": list[list], "total": int}`; returns HTTP 404 for a table not in the allowlist. `limit` is capped at 200.

- [ ] **Step 1: Write the failing tests**

Add to `tests/dashboard/test_app.py`. The existing `client` fixture only exposes the `TestClient`, not the underlying `Store`, so seed data through a second fixture that shares the same store:

```python
@pytest.fixture
def seeded_client(tmp_path):
    from scanner.classifier.skeleton import Identity

    store = Store(tmp_path / "test.db")
    store.create_schema()
    store.record_contract("0xaaa", Identity(length=10289, digest="66ec05e1cc0db80a5ee0"), 100)
    store.record_contract("0xbbb", Identity(length=6660, digest="5093b1e0e624e05956e4"), 101)
    store.commit()
    with TestClient(create_app(store)) as c:
        yield c
    store.close()


def test_rows_endpoint_returns_seeded_data(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows")
    assert resp.status_code == 200
    data = resp.json()
    assert data["total"] == 2
    assert data["columns"] == ["address", "length", "digest", "first_seen_block"]
    assert len(data["rows"]) == 2


def test_rows_endpoint_respects_limit_and_offset(seeded_client):
    resp = seeded_client.get("/api/tables/contracts/rows?limit=1&offset=1")
    data = resp.json()
    assert len(data["rows"]) == 1
    assert data["total"] == 2


def test_rows_endpoint_404s_on_unknown_table(client):
    resp = client.get("/api/tables/secrets/rows")
    assert resp.status_code == 404
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/dashboard/test_app.py -v`
Expected: FAIL with 404 (route doesn't exist yet, FastAPI returns 404 for all of them — the `test_rows_endpoint_404s_on_unknown_table` test will falsely pass; confirm the other two FAIL on missing `total`/`columns` keys or a 404 status).

- [ ] **Step 3: Implement the rows endpoint**

In `src/scanner/dashboard/app.py`, add the import and route:

```python
from fastapi import FastAPI, HTTPException
```

(replaces the single-name import from Task 2)

Add inside `create_app`, after the `list_tables` route:

```python
    @app.get("/api/tables/{table}/rows")
    def table_rows(table: str, limit: int = 50, offset: int = 0) -> dict:
        limit = min(limit, 200)
        try:
            columns, rows = store.table_rows(table, limit=limit, offset=offset)
            total = store.table_row_count(table)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"unknown table: {table}")
        return {"columns": columns, "rows": rows, "total": total}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/dashboard/test_app.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/scanner/dashboard/app.py tests/dashboard/test_app.py
git commit -m "feat(dashboard): add paginated rows endpoint"
```

---

### Task 4: Static dashboard page + `/` route

**Files:**
- Create: `src/scanner/dashboard/static/index.html`
- Modify: `src/scanner/dashboard/app.py`
- Test: `tests/dashboard/test_app.py`

**Interfaces:**
- Consumes: `create_app` from Tasks 2-3; the `/api/tables` and `/api/tables/{table}/rows` JSON contracts those tasks defined.
- Produces (for Task 5): `GET /` serving `dashboard/static/index.html` — a complete, functional browser UI. Nothing downstream calls this programmatically; Task 5 only needs `create_app` itself.

- [ ] **Step 1: Write the failing test**

Add to `tests/dashboard/test_app.py`:

```python
def test_index_route_serves_html(client):
    resp = client.get("/")
    assert resp.status_code == 200
    assert "text/html" in resp.headers["content-type"]
    assert "Scanner Dashboard" in resp.text
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/dashboard/test_app.py::test_index_route_serves_html -v`
Expected: FAIL with 404 (no `/` route yet).

- [ ] **Step 3: Create the static page**

Create `src/scanner/dashboard/static/index.html`:

```html
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Scanner Dashboard</title>
<style>
  body { font-family: system-ui, sans-serif; margin: 2rem; color: #1a1a1a; }
  h1 { font-size: 1.25rem; }
  .tabs { display: flex; gap: 0.5rem; margin-bottom: 1rem; }
  .tab { padding: 0.4rem 0.8rem; border: 1px solid #ccc; border-radius: 4px; background: #f5f5f5; cursor: pointer; }
  .tab.active { background: #1a1a1a; color: #fff; }
  .schema { font-size: 0.85rem; color: #555; margin-bottom: 0.75rem; }
  table { border-collapse: collapse; width: 100%; font-size: 0.9rem; }
  th, td { border: 1px solid #ddd; padding: 0.35rem 0.6rem; text-align: left; white-space: nowrap; }
  th { background: #f0f0f0; }
  .pager { margin-top: 0.75rem; display: flex; gap: 0.5rem; align-items: center; }
  button { padding: 0.3rem 0.7rem; cursor: pointer; }
  button:disabled { cursor: default; opacity: 0.5; }
</style>
</head>
<body>
<h1>Scanner Dashboard</h1>
<div class="tabs" id="tabs"></div>
<div class="schema" id="schema"></div>
<div id="table-container"></div>
<div class="pager">
  <button id="prev">Prev</button>
  <span id="pageinfo"></span>
  <button id="next">Next</button>
</div>

<script>
const LIMIT = 50;
let tables = [];
let current = null;
let offset = 0;

async function loadTables() {
  const resp = await fetch('/api/tables');
  tables = await resp.json();
  const tabsEl = document.getElementById('tabs');
  tabsEl.innerHTML = '';
  tables.forEach(t => {
    const btn = document.createElement('button');
    btn.className = 'tab';
    btn.textContent = t.name;
    btn.id = 'tab-' + t.name;
    btn.onclick = () => selectTable(t.name);
    tabsEl.appendChild(btn);
  });
  if (tables.length > 0) {
    selectTable(tables[0].name);
  }
}

function selectTable(name) {
  current = name;
  offset = 0;
  document.querySelectorAll('.tab').forEach(el => el.classList.remove('active'));
  document.getElementById('tab-' + name).classList.add('active');
  const table = tables.find(t => t.name === name);
  document.getElementById('schema').textContent =
    'columns: ' + table.columns.map(c => c.name + ' (' + c.type + ')').join(', ');
  loadRows();
}

async function loadRows() {
  const resp = await fetch(`/api/tables/${current}/rows?limit=${LIMIT}&offset=${offset}`);
  const data = await resp.json();
  renderTable(data.columns, data.rows);
  renderPager(data.total);
}

function renderTable(columns, rows) {
  const container = document.getElementById('table-container');
  const table = document.createElement('table');
  const thead = document.createElement('thead');
  const headRow = document.createElement('tr');
  columns.forEach(c => {
    const th = document.createElement('th');
    th.textContent = c;
    headRow.appendChild(th);
  });
  thead.appendChild(headRow);
  table.appendChild(thead);
  const tbody = document.createElement('tbody');
  rows.forEach(row => {
    const tr = document.createElement('tr');
    row.forEach(value => {
      const td = document.createElement('td');
      td.textContent = value;
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  container.innerHTML = '';
  container.appendChild(table);
}

function renderPager(total) {
  const pageStart = total === 0 ? 0 : offset + 1;
  const pageEnd = Math.min(offset + LIMIT, total);
  document.getElementById('pageinfo').textContent = `${pageStart}-${pageEnd} of ${total}`;
  document.getElementById('prev').disabled = offset === 0;
  document.getElementById('next').disabled = offset + LIMIT >= total;
}

document.getElementById('prev').onclick = () => {
  offset = Math.max(0, offset - LIMIT);
  loadRows();
};
document.getElementById('next').onclick = () => {
  offset = offset + LIMIT;
  loadRows();
};

loadTables();
</script>
</body>
</html>
```

- [ ] **Step 4: Wire up the `/` route**

In `src/scanner/dashboard/app.py`, add near the top (after the `fastapi` import):

```python
from pathlib import Path

from fastapi.responses import FileResponse
```

Add module-level constant, after the imports:

```python
STATIC_DIR = Path(__file__).parent / "static"
```

Add inside `create_app`, before the `list_tables` route:

```python
    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")
```

- [ ] **Step 5: Run test to verify it passes**

Run: `uv run pytest tests/dashboard/test_app.py -v`
Expected: PASS (all tests in the file).

- [ ] **Step 6: Commit**

```bash
git add src/scanner/dashboard/app.py src/scanner/dashboard/static/index.html tests/dashboard/test_app.py
git commit -m "feat(dashboard): serve static browser UI at /"
```

---

### Task 5: `resolve_db_path` helper + `dashboard` CLI subcommand

**Files:**
- Modify: `src/scanner/config.py`
- Modify: `src/scanner/cli.py`
- Test: `tests/test_config.py`
- Test: `tests/test_cli.py` (new)

**Interfaces:**
- Consumes: `scanner.dashboard.app.create_app` (Tasks 2-4), `Store` (existing), `Config.load` (existing).
- Produces: `scanner.config.resolve_db_path(db_path: Path | str | None) -> Path | str`; `scanner.cli._load_dashboard_app(store: Store) -> tuple[ModuleType, FastAPI]`; `scanner.cli._dashboard(db_path: Path | str, port: int) -> int`; `dashboard` subcommand (with `--port`, default `8000`) wired into `scanner.cli.main`.

- [ ] **Step 1: Write the failing `resolve_db_path` tests**

Add to `tests/test_config.py`:

```python
from scanner.config import resolve_db_path


def test_resolve_db_path_defaults_to_scanner_db():
    assert resolve_db_path(None) == Path("scanner.db")


def test_resolve_db_path_wraps_sqlite_string_in_path():
    assert resolve_db_path("custom.db") == Path("custom.db")


def test_resolve_db_path_leaves_postgres_url_as_string():
    url = "postgresql://user:pass@host/db"
    assert resolve_db_path(url) == url
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_config.py -k resolve_db_path -v`
Expected: FAIL with `ImportError: cannot import name 'resolve_db_path'`.

- [ ] **Step 3: Extract `resolve_db_path` and use it in `Config.load`**

In `src/scanner/config.py`, add this function above the `Config` class (after `_require`):

```python
def resolve_db_path(db_path: Path | str | None) -> Path | str:
    """Normalize a --db/DATABASE_URL value the same way for every entry point."""
    if db_path is None:
        return Path("scanner.db")
    if isinstance(db_path, str) and not db_path.startswith("postgresql://"):
        return Path(db_path)
    return db_path
```

Replace the body of `Config.load` (the `if db_path is None: ... elif ...` block) with:

```python
    @classmethod
    def load(cls, db_path: Path | str | None = None) -> Config:
        load_dotenv()
        db_path = resolve_db_path(db_path)
        return cls(
            public_rpc=_require("PUBLIC_RPC"),
            quicknode_https=_require("QUICKNODE_HTTPS"),
            db_path=db_path,
        )
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_config.py -v`
Expected: PASS (all tests in the file, including pre-existing ones — `Config.load`'s behavior is unchanged, just refactored).

- [ ] **Step 5: Commit**

```bash
git add src/scanner/config.py tests/test_config.py
git commit -m "refactor(config): extract resolve_db_path so non-Config callers can share it"
```

- [ ] **Step 6: Write the failing CLI tests**

Create `tests/test_cli.py`:

```python
from pathlib import Path

import pytest

from scanner import cli


@pytest.fixture(autouse=True)
def _no_database_url(monkeypatch):
    # Tests must not depend on a developer-local DATABASE_URL env var.
    monkeypatch.delenv("DATABASE_URL", raising=False)


def test_dashboard_missing_dependencies_prints_actionable_message(tmp_path, monkeypatch, capsys):
    def fake_load(store):
        raise ImportError("no uvicorn")

    monkeypatch.setattr(cli, "_load_dashboard_app", fake_load)
    exit_code = cli._dashboard(tmp_path / "t.db", 8000)
    captured = capsys.readouterr()
    assert exit_code == 1
    assert "dashboard" in captured.err.lower()


def test_dashboard_runs_server_with_resolved_app(tmp_path, monkeypatch):
    calls = {}

    class FakeUvicorn:
        @staticmethod
        def run(app, host, port):
            calls["app"] = app
            calls["host"] = host
            calls["port"] = port

    monkeypatch.setattr(cli, "_load_dashboard_app", lambda store: (FakeUvicorn, "the-app"))
    exit_code = cli._dashboard(tmp_path / "t.db", 9000)
    assert exit_code == 0
    assert calls == {"app": "the-app", "host": "127.0.0.1", "port": 9000}


def test_main_dispatches_dashboard_command_with_resolved_db_path(monkeypatch):
    calls = {}
    monkeypatch.setattr(
        cli, "_dashboard",
        lambda db_path, port: calls.update(db_path=db_path, port=port) or 0,
    )
    exit_code = cli.main(["--db", "custom.db", "dashboard", "--port", "9001"])
    assert exit_code == 0
    assert calls == {"db_path": Path("custom.db"), "port": 9001}


def test_main_dashboard_defaults_to_port_8000(monkeypatch):
    calls = {}
    monkeypatch.setattr(
        cli, "_dashboard",
        lambda db_path, port: calls.update(db_path=db_path, port=port) or 0,
    )
    cli.main(["dashboard"])
    assert calls["port"] == 8000
    assert calls["db_path"] == Path("scanner.db")
```

- [ ] **Step 7: Run tests to verify they fail**

Run: `uv run pytest tests/test_cli.py -v`
Expected: FAIL with `AttributeError: module 'scanner.cli' has no attribute '_load_dashboard_app'` (and similarly for `_dashboard`, and dispatch tests fail with a `SystemExit`/argparse error since `dashboard` isn't a registered subcommand yet).

- [ ] **Step 8: Implement the CLI subcommand**

In `src/scanner/cli.py`, change the import line:

```python
from scanner.config import Config
```

to:

```python
from scanner.config import Config, resolve_db_path
```

Add these two functions after `_calibrate` (and before `main`):

```python
def _load_dashboard_app(store: Store):
    import uvicorn

    from scanner.dashboard.app import create_app

    return uvicorn, create_app(store)


def _dashboard(db_path: Path | str, port: int) -> int:
    store = Store(db_path)
    store.create_schema()
    try:
        try:
            uvicorn, app = _load_dashboard_app(store)
        except ImportError:
            print(
                "fastapi/uvicorn are required for the dashboard. Install with: "
                "uv pip install -e '.[dashboard]'",
                file=sys.stderr,
            )
            return 1
        uvicorn.run(app, host="127.0.0.1", port=port)
        return 0
    finally:
        store.close()
```

In `main`, change:

```python
    sub.add_parser("backfill", help="scan Initialize logs from genesis to head")
    sub.add_parser("calibrate", help="run the Phase 2 gate; exit 1 on failure")

    args = parser.parse_args(argv)
    config = Config.load(db_path=args.db)

    if args.command == "backfill":
        return asyncio.run(_backfill(config))
    return _calibrate(config)
```

to:

```python
    sub.add_parser("backfill", help="scan Initialize logs from genesis to head")
    sub.add_parser("calibrate", help="run the Phase 2 gate; exit 1 on failure")
    dashboard_parser = sub.add_parser(
        "dashboard", help="serve a read-only data browser on localhost"
    )
    dashboard_parser.add_argument(
        "--port", type=int, default=8000, help="port to serve the dashboard on (default: 8000)"
    )

    args = parser.parse_args(argv)

    if args.command == "dashboard":
        return _dashboard(resolve_db_path(args.db), args.port)

    config = Config.load(db_path=args.db)
    if args.command == "backfill":
        return asyncio.run(_backfill(config))
    return _calibrate(config)
```

- [ ] **Step 9: Run tests to verify they pass**

Run: `uv run pytest tests/test_cli.py -v`
Expected: PASS.

Then run the full suite to confirm nothing else broke:

Run: `uv run pytest -v`
Expected: PASS (all tests in the repo).

- [ ] **Step 10: Commit**

```bash
git add src/scanner/cli.py tests/test_cli.py
git commit -m "feat(cli): add dashboard subcommand"
```

---

### Task 6: Manual verification

**Files:** none (verification only).

- [ ] **Step 1: Seed or reuse a local database**

If `scanner.db` already has data from a prior backfill, use it as-is. Otherwise create a small amount of test data via the Python REPL:

```bash
uv run python -c "
from scanner.store import Store
from scanner.classifier.skeleton import Identity
s = Store('scanner.db')
s.create_schema()
s.record_contract('0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa', Identity(length=100, digest='deadbeef'), 1)
s.commit()
s.close()
"
```

- [ ] **Step 2: Run the dashboard**

Run: `uv run python -m scanner dashboard`
Expected: uvicorn starts and logs `Uvicorn running on http://127.0.0.1:8000`.

- [ ] **Step 3: Verify in the browser**

Open `http://127.0.0.1:8000`. Confirm:
- All four tabs (`contracts`, `identities`, `pools`, `cursors`) appear.
- Each tab shows its schema (column names + types) and its row data.
- The `contracts` tab shows the seeded row from Step 1.
- Prev/Next pagination buttons are disabled/enabled correctly (both disabled when there's only one page).

- [ ] **Step 4: Stop the server**

Press `Ctrl+C` in the terminal running the dashboard.
