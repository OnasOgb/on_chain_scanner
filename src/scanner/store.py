"""SQLite or PostgreSQL persistence.

Identity is (length, digest), so many contract addresses collapse onto one
launchpad identity — the point of skeleton normalization.
"""

from __future__ import annotations

import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

try:
    import psycopg2
    import psycopg2.extras
except ImportError:
    psycopg2 = None

from scanner.classifier.score import Label, Verdict
from scanner.classifier.skeleton import Identity
from scanner.config import POOL_MANAGER

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS identities (
    length      INTEGER NOT NULL,
    digest      TEXT    NOT NULL,
    label       TEXT    NOT NULL,
    score       INTEGER NOT NULL,
    permissions INTEGER NOT NULL DEFAULT 0,
    bonding_curve INTEGER NOT NULL DEFAULT 0,
    reasons     TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (length, digest)
);

CREATE TABLE IF NOT EXISTS contracts (
    address          TEXT    PRIMARY KEY,
    length           INTEGER NOT NULL,
    digest           TEXT    NOT NULL,
    first_seen_block INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contracts_identity ON contracts (length, digest);

CREATE TABLE IF NOT EXISTS pools (
    pool_id      TEXT    PRIMARY KEY,
    hook         TEXT    NOT NULL,
    currency0    TEXT    NOT NULL,
    currency1    TEXT    NOT NULL,
    block_number INTEGER NOT NULL,
    factory      TEXT    NOT NULL DEFAULT '{POOL_MANAGER}',
    deployer     TEXT    NOT NULL DEFAULT '',
    tx_hash      TEXT    NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_pools_hook ON pools (hook);
CREATE INDEX IF NOT EXISTS idx_pools_block ON pools (block_number);

CREATE TABLE IF NOT EXISTS tokens (
    address TEXT PRIMARY KEY,
    name    TEXT NOT NULL DEFAULT '',
    symbol  TEXT NOT NULL DEFAULT '',
    ok      INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cursors (
    name         TEXT    PRIMARY KEY,
    block_number INTEGER NOT NULL
);
"""

ZERO_ADDRESS = "0x" + "00" * 20

KNOWN_TABLES = ("contracts", "identities", "pools", "tokens", "cursors")

# Text search columns (OR). Identifiers are allowlisted, never taken from input.
_Q_COLUMNS = {
    "contracts": ("address", "digest"),
    "identities": ("digest", "label", "reasons"),
    "pools": ("pool_id", "hook", "currency0", "currency1", "factory", "deployer", "tx_hash"),
    "tokens": ("address", "name", "symbol"),
    "cursors": ("name",),
}

# Creation proxy: there is no created_at timestamp, only first-seen block.
_BLOCK_COLUMNS = {
    "contracts": "first_seen_block",
    "pools": "block_number",
}

_TABLE_COLUMNS = {
    "contracts": ("address", "length", "digest", "first_seen_block"),
    "identities": ("length", "digest", "label", "score", "permissions", "bonding_curve", "reasons"),
    "pools": (
        "pool_id", "hook", "factory", "deployer", "currency0", "currency1",
        "block_number", "tx_hash", "created_at",
        "token0_symbol", "token0_name", "token1_symbol", "token1_name",
    ),
    "tokens": ("address", "name", "symbol", "ok"),
    "cursors": ("name", "block_number"),
}

_DEFAULT_SORT = {
    "contracts": ("first_seen_block", "desc"),
    "identities": ("score", "desc"),
    "pools": ("block_number", "desc"),
    "tokens": ("symbol", "asc"),
    "cursors": ("name", "asc"),
}

_POOL_SORT_SQL = {
    "pool_id": "p.pool_id",
    "hook": "p.hook",
    "factory": "p.factory",
    "deployer": "p.deployer",
    "currency0": "p.currency0",
    "currency1": "p.currency1",
    "block_number": "p.block_number",
    "tx_hash": "p.tx_hash",
    "created_at": "p.block_number",
    "token0_symbol": "COALESCE(t0.symbol, '')",
    "token0_name": "COALESCE(t0.name, '')",
    "token1_symbol": "COALESCE(t1.symbol, '')",
    "token1_name": "COALESCE(t1.name, '')",
}


def resolve_order(
    table: str, sort: str | None = None, direction: str | None = None
) -> tuple[str, str, str]:
    """Return `(sql, column, direction)` for an allowlisted ORDER BY.

    Unknown table/column/direction raises ValueError. Identifiers never come
    from unsanitized input — only from `_TABLE_COLUMNS`.
    """
    if table not in _TABLE_COLUMNS:
        raise ValueError(f"unknown table: {table!r}")
    allowed = _TABLE_COLUMNS[table]
    default_col, default_dir = _DEFAULT_SORT[table]
    col = (sort or "").strip()
    dir_ = (direction or "").strip().lower()
    if not col:
        col, dir_ = default_col, default_dir
    else:
        if col not in allowed:
            raise ValueError(f"unknown sort column: {col!r}")
        if not dir_:
            dir_ = "desc"
        elif dir_ not in {"asc", "desc"}:
            raise ValueError(f"unknown sort direction: {direction!r}")
    tie = allowed[0]
    sql = f"{col} {dir_.upper()}" if col == tie else f"{col} {dir_.upper()}, {tie} ASC"
    return sql, col, dir_


def _is_stale_conn(exc: BaseException) -> bool:
    """Neon/PgBouncer drops idle SSL sessions; psycopg2 surfaces that as these."""
    if psycopg2 is not None and isinstance(
        exc, (psycopg2.OperationalError, psycopg2.InterfaceError)
    ):
        return True
    return type(exc).__name__ in {"OperationalError", "InterfaceError", "SSLError"}


class Store:
    def __init__(self, db_path: Path | str | None) -> None:
        self._is_postgres = False
        self._database_url: str | None = None
        self._lock = threading.Lock()

        if db_path is None:
            # check_same_thread=False allows SQLite to be used from FastAPI's async thread pool
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
        elif isinstance(db_path, str) and db_path.startswith("postgresql://"):
            if psycopg2 is None:
                raise ImportError("psycopg2 required for PostgreSQL; install with: uv pip install psycopg2-binary")
            self._is_postgres = True
            self._database_url = db_path
            self._conn = self._connect_postgres(db_path)
        else:
            # check_same_thread=False allows SQLite to be used from FastAPI's async thread pool
            self._conn = sqlite3.connect(
                db_path if isinstance(db_path, Path) else Path(db_path),
                check_same_thread=False,
            )
            self._conn.execute("PRAGMA journal_mode=WAL")

    def _connect_postgres(self, url: str):
        return psycopg2.connect(
            url,
            keepalives=1,
            keepalives_idle=30,
            keepalives_interval=10,
            keepalives_count=3,
            connect_timeout=10,
        )

    def _reconnect(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
        assert self._database_url is not None
        self._conn = self._connect_postgres(self._database_url)

    def _pg(self, fn):
        """Run fn(conn), reconnecting once if Neon closed the SSL session."""
        with self._lock:
            try:
                return fn(self._conn)
            except Exception as exc:
                if not self._is_postgres or not _is_stale_conn(exc):
                    raise
                self._reconnect()
                return fn(self._conn)

    def create_schema(self) -> None:
        statements = [s.strip() for s in SCHEMA.split(";") if s.strip()]
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    for stmt in statements:
                        cursor.execute(stmt)
                    conn.commit()
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        self._ensure_pool_columns()
        self._ensure_pool_indexes()

    def _live_column_names(self, table: str) -> set[str]:
        if self._is_postgres:
            rows = self._execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ?",
                (table,),
            )
            return {row[0] for row in rows}
        return {row[1] for row in self._conn.execute(f"PRAGMA table_info({table})").fetchall()}

    def _ensure_pool_columns(self) -> None:
        """Add factory/deployer/tx_hash onto older pools tables created before those columns."""
        existing = {name.lower() for name in self._live_column_names("pools")}
        extras = (
            ("factory", f"TEXT NOT NULL DEFAULT '{POOL_MANAGER}'"),
            ("deployer", "TEXT NOT NULL DEFAULT ''"),
            ("tx_hash", "TEXT NOT NULL DEFAULT ''"),
        )
        for col, decl in extras:
            if col in existing:
                continue
            sql = f"ALTER TABLE pools ADD COLUMN {col} {decl}"
            if self._is_postgres:
                def run(conn, statement=sql):
                    cursor = conn.cursor()
                    try:
                        cursor.execute(statement)
                        conn.commit()
                    finally:
                        cursor.close()

                self._pg(run)
            else:
                self._conn.execute(sql)
                self._conn.commit()

    def _ensure_pool_indexes(self) -> None:
        sql = "CREATE INDEX IF NOT EXISTS idx_pools_block ON pools (block_number)"
        if self._is_postgres:
            def run(conn, statement=sql):
                cursor = conn.cursor()
                try:
                    cursor.execute(statement)
                    conn.commit()
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.execute(sql)
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def commit(self) -> None:
        if self._is_postgres:
            self._pg(lambda conn: conn.commit())
        else:
            self._conn.commit()

    def _execute(self, sql: str, params: tuple = ()) -> list:
        """Execute SQL, converting SQLite ? placeholders to PostgreSQL %s if needed."""
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(sql.replace("?", "%s"), params)
                    return cursor.fetchall()
                finally:
                    cursor.close()

            return self._pg(run)
        return self._conn.execute(sql, params).fetchall()

    # --- cursors ---------------------------------------------------------

    def get_cursor(self, name: str) -> int:
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "SELECT block_number FROM cursors WHERE name = %s", (name,)
                    )
                    return cursor.fetchone()
                finally:
                    cursor.close()

            row = self._pg(run)
        else:
            row = self._conn.execute(
                "SELECT block_number FROM cursors WHERE name = ?", (name,)
            ).fetchone()
        return row[0] if row else 0

    def set_cursor(self, name: str, block_number: int) -> None:
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "INSERT INTO cursors (name, block_number) VALUES (%s, %s) "
                        "ON CONFLICT(name) DO UPDATE SET block_number = excluded.block_number",
                        (name, block_number),
                    )
                    conn.commit()
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.execute(
                "INSERT INTO cursors (name, block_number) VALUES (?, ?) "
                "ON CONFLICT(name) DO UPDATE SET block_number = excluded.block_number",
                (name, block_number),
            )
            self._conn.commit()

    # --- contracts and identities ---------------------------------------

    def known_contract(self, address: str) -> bool:
        rows = self._execute("SELECT 1 FROM contracts WHERE address = ?", (address.lower(),))
        return len(rows) > 0

    def record_contract(self, address: str, identity: Identity, block_number: int) -> None:
        """Record a contract address mapped to an identity.

        Note: Callers must call commit() to persist writes to disk.
        """
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "INSERT INTO contracts (address, length, digest, first_seen_block) "
                        "VALUES (%s, %s, %s, %s) ON CONFLICT(address) DO NOTHING",
                        (address.lower(), identity.length, identity.digest, block_number),
                    )
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.execute(
                "INSERT INTO contracts (address, length, digest, first_seen_block) "
                "VALUES (?, ?, ?, ?) ON CONFLICT(address) DO NOTHING",
                (address.lower(), identity.length, identity.digest, block_number),
            )

    def record_verdict(self, verdict: Verdict) -> None:
        """Record a computed verdict for an identity.

        Note: Callers must call commit() to persist writes to disk.
        """
        params = (
            verdict.identity.length,
            verdict.identity.digest,
            str(verdict.label),
            verdict.score,
            int(verdict.signals.permissions),
            int(verdict.signals.bonding_curve),
            ",".join(verdict.reasons),
        )
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "INSERT INTO identities (length, digest, label, score, permissions, "
                        "bonding_curve, reasons) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT(length, digest) DO UPDATE SET "
                        "label = excluded.label, score = excluded.score, permissions = excluded.permissions, "
                        "bonding_curve = excluded.bonding_curve, reasons = excluded.reasons",
                        params,
                    )
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.execute(
                "INSERT INTO identities (length, digest, label, score, permissions, "
                "bonding_curve, reasons) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(length, digest) DO UPDATE SET "
                "label = excluded.label, score = excluded.score, permissions = excluded.permissions, "
                "bonding_curve = excluded.bonding_curve, reasons = excluded.reasons",
                params,
            )

    def verdict_for(self, identity: Identity) -> tuple[Label, int] | None:
        rows = self._execute(
            "SELECT label, score FROM identities WHERE length = ? AND digest = ?",
            (identity.length, identity.digest),
        )
        row = rows[0] if rows else None
        return (Label(row[0]), row[1]) if row else None

    # --- pools -----------------------------------------------------------

    def record_pool(
        self,
        pool_id: str,
        hook: str,
        currency0: str,
        currency1: str,
        block_number: int,
        factory: str | None = None,
        deployer: str | None = None,
        tx_hash: str | None = None,
    ) -> None:
        """Record a liquidity pool.

        Non-empty tx_hash/deployer upsert onto an existing row so enrich can
        fill historical pools without clobbering later values with blanks.

        Note: Callers must call commit() to persist writes to disk.
        """
        params = (
            pool_id.lower(),
            hook.lower(),
            currency0.lower(),
            currency1.lower(),
            block_number,
            (factory or POOL_MANAGER).lower(),
            (deployer or "").lower(),
            (tx_hash or "").lower(),
        )
        sql = (
            "INSERT INTO pools (pool_id, hook, currency0, currency1, block_number, "
            "factory, deployer, tx_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(pool_id) DO UPDATE SET "
            "tx_hash = CASE WHEN excluded.tx_hash != '' THEN excluded.tx_hash ELSE pools.tx_hash END, "
            "deployer = CASE WHEN excluded.deployer != '' THEN excluded.deployer ELSE pools.deployer END"
        )
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(sql.replace("?", "%s"), params)
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.execute(sql, params)

    def record_pools(
        self,
        rows: list[tuple[str, str, str, str, int, str | None, str | None, str | None]],
    ) -> None:
        """Batch `record_pool`. Empty `rows` is a no-op. Commit separately."""
        if not rows:
            return
        params_list = [
            (
                pool_id.lower(),
                hook.lower(),
                currency0.lower(),
                currency1.lower(),
                block_number,
                (factory or POOL_MANAGER).lower(),
                (deployer or "").lower(),
                (tx_hash or "").lower(),
            )
            for pool_id, hook, currency0, currency1, block_number, factory, deployer, tx_hash in rows
        ]
        sql = (
            "INSERT INTO pools (pool_id, hook, currency0, currency1, block_number, "
            "factory, deployer, tx_hash) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(pool_id) DO UPDATE SET "
            "tx_hash = CASE WHEN excluded.tx_hash != '' THEN excluded.tx_hash ELSE pools.tx_hash END, "
            "deployer = CASE WHEN excluded.deployer != '' THEN excluded.deployer ELSE pools.deployer END"
        )
        if self._is_postgres:
            def run(conn):
                from psycopg2.extras import execute_batch

                cursor = conn.cursor()
                try:
                    execute_batch(cursor, sql.replace("?", "%s"), params_list, page_size=200)
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.executemany(sql, params_list)

    def pool_ids_with_deployer(self) -> set[str]:
        rows = self._execute(
            "SELECT pool_id FROM pools WHERE deployer IS NOT NULL AND deployer != ''"
        )
        return {row[0] for row in rows}

    def pool_has_deployer(self, pool_id: str) -> bool:
        rows = self._execute(
            "SELECT deployer FROM pools WHERE pool_id = ?",
            (pool_id.lower(),),
        )
        return bool(rows and rows[0][0])

    def pool_tx_hash(self, pool_id: str) -> str:
        rows = self._execute(
            "SELECT tx_hash FROM pools WHERE pool_id = ?",
            (pool_id.lower(),),
        )
        return rows[0][0] if rows else ""

    def missing_deployers(self) -> list[str]:
        rows = self._execute("SELECT pool_id FROM pools WHERE deployer = '' OR deployer IS NULL")
        return [row[0] for row in rows]

    def known_token(self, address: str) -> bool:
        rows = self._execute("SELECT 1 FROM tokens WHERE address = ?", (address.lower(),))
        return len(rows) > 0

    def unknown_currencies(self) -> list[str]:
        rows = self._execute(
            "SELECT DISTINCT addr FROM ("
            "SELECT LOWER(currency0) AS addr FROM pools "
            "UNION "
            "SELECT LOWER(currency1) AS addr FROM pools"
            ") WHERE addr != ? AND addr NOT IN (SELECT address FROM tokens)",
            (ZERO_ADDRESS,),
        )
        return [row[0] for row in rows]

    def upsert_token(self, address: str, name: str, symbol: str, ok: int) -> None:
        params = (address.lower(), name or "", symbol or "", int(ok))
        sql = (
            "INSERT INTO tokens (address, name, symbol, ok) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(address) DO UPDATE SET "
            "name = excluded.name, symbol = excluded.symbol, ok = excluded.ok"
        )
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(sql.replace("?", "%s"), params)
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.execute(sql, params)

    def get_meta(self, key: str) -> str | None:
        rows = self._execute("SELECT value FROM meta WHERE key = ?", (key,))
        return rows[0][0] if rows else None

    def set_meta(self, key: str, value: str) -> None:
        params = (key, value)
        sql = (
            "INSERT INTO meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value"
        )
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(sql.replace("?", "%s"), params)
                    conn.commit()
                finally:
                    cursor.close()

            self._pg(run)
        else:
            self._conn.execute(sql, params)
            self._conn.commit()

    def created_at_iso(self, block_number: int) -> str:
        genesis = self.get_meta("genesis_unix")
        block_ms = self.get_meta("block_ms")
        if genesis is None or block_ms is None:
            return ""
        ts = float(genesis) + int(block_number) * float(block_ms) / 1000.0
        return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _pool_dashboard_filter(self, filters: dict | None) -> tuple[str, list]:
        filters = filters or {}
        clauses: list[str] = []
        params: list = []
        q = str(filters.get("q") or "").strip()
        if q:
            like = f"%{q.lower()}%"
            cols = (
                "p.pool_id", "p.hook", "p.currency0", "p.currency1",
                "p.factory", "p.deployer", "p.tx_hash",
                "t0.symbol", "t0.name", "t1.symbol", "t1.name",
            )
            clauses.append(
                "(" + " OR ".join(f"LOWER(COALESCE({c}, '')) LIKE ?" for c in cols) + ")"
            )
            params.extend([like] * len(cols))
        if filters.get("from_block") not in (None, ""):
            clauses.append("p.block_number >= ?")
            params.append(int(filters["from_block"]))
        if filters.get("to_block") not in (None, ""):
            clauses.append("p.block_number <= ?")
            params.append(int(filters["to_block"]))
        if not clauses:
            return "", []
        return " WHERE " + " AND ".join(clauses), params

    def pool_dashboard_count(self, filters: dict | None = None) -> int:
        where, params = self._pool_dashboard_filter(filters)
        q = str((filters or {}).get("q") or "").strip()
        join = (
            "LEFT JOIN tokens t0 ON t0.address = p.currency0 "
            "LEFT JOIN tokens t1 ON t1.address = p.currency1 "
            if q else ""
        )
        rows = self._execute(
            f"SELECT COUNT(*) FROM pools p {join}{where}",
            tuple(params),
        )
        return rows[0][0]

    def pool_dashboard_rows(
        self,
        limit: int,
        offset: int,
        filters: dict | None = None,
        sort: str | None = None,
        direction: str | None = None,
    ) -> tuple[list[str], list[tuple]]:
        _, col, dir_ = resolve_order("pools", sort, direction)
        order_expr = _POOL_SORT_SQL.get(col, "p.block_number")
        order_sql = f"{order_expr} {dir_.upper()}, p.pool_id ASC"
        where, params = self._pool_dashboard_filter(filters)
        rows = self._execute(
            "SELECT p.pool_id, p.hook, p.factory, p.deployer, p.currency0, p.currency1, "
            "p.block_number, p.tx_hash, t0.symbol, t0.name, t1.symbol, t1.name "
            "FROM pools p "
            "LEFT JOIN tokens t0 ON t0.address = p.currency0 "
            "LEFT JOIN tokens t1 ON t1.address = p.currency1"
            f"{where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            tuple(params) + (limit, offset),
        )
        columns = [
            "pool_id", "hook", "factory", "deployer",
            "currency0", "token0_symbol", "token0_name",
            "currency1", "token1_symbol", "token1_name",
            "block_number", "created_at", "tx_hash",
        ]
        out: list[tuple] = []
        for row in rows:
            (
                pool_id, hook, factory, deployer, currency0, currency1,
                block_number, tx_hash, s0, n0, s1, n1,
            ) = row
            out.append((
                pool_id,
                hook,
                factory,
                deployer or "",
                currency0,
                s0 or "",
                n0 or "",
                currency1,
                s1 or "",
                n1 or "",
                block_number,
                self.created_at_iso(block_number),
                tx_hash or "",
            ))
        return columns, out

    def top_hooks_by_pool_count(self, limit: int) -> list[tuple[str, int]]:
        rows = self._execute(
            "SELECT hook, COUNT(*) AS n FROM pools "
            "WHERE hook != ? GROUP BY hook ORDER BY n DESC, hook ASC LIMIT ?",
            ("0x" + "00" * 20, limit),
        )
        return [(row[0], row[1]) for row in rows]

    def label_for_address(self, address: str) -> Label | None:
        rows = self._execute(
            "SELECT i.label FROM contracts c "
            "JOIN identities i ON i.length = c.length AND i.digest = c.digest "
            "WHERE c.address = ?",
            (address.lower(),),
        )
        row = rows[0] if rows else None
        return Label(row[0]) if row else None

    def label_counts(self) -> dict[str, int]:
        rows = self._execute("SELECT label, COUNT(*) FROM identities GROUP BY label")
        return {row[0]: row[1] for row in rows}

    def identity_groups(self, min_size: int = 2) -> list[tuple[Identity, list[str]]]:
        """Group contract addresses that share one identity.

        Only groups with at least `min_size` member addresses are returned,
        ordered by group size descending (largest collisions first), then by
        identity for a stable tiebreak. This is the collision-group report
        the design spec calls for under Phase 2 verification: a suspiciously
        large group -- especially one with a small skeleton length -- is the
        signature of over-merging (distinct contracts collapsed onto one
        identity), which is exactly what the strip_metadata truncation bug
        produced before it was fixed.
        """
        rows = self._execute(
            "SELECT length, digest, address FROM contracts ORDER BY length, digest, address"
        )
        groups: dict[tuple[int, str], list[str]] = {}
        for length, digest, address in rows:
            groups.setdefault((length, digest), []).append(address)
        return sorted(
            (
                (Identity(length=length, digest=digest), addresses)
                for (length, digest), addresses in groups.items()
                if len(addresses) >= min_size
            ),
            key=lambda item: (-len(item[1]), item[0].length, item[0].digest),
        )

    def identity_stats(self) -> dict[str, int]:
        contracts = self._execute("SELECT COUNT(*) FROM contracts")[0][0]
        identities = self._execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT length, digest FROM contracts)"
        )[0][0]
        pools = self._execute("SELECT COUNT(*) FROM pools")[0][0]
        return {"contracts": contracts, "identities": identities, "pools": pools}

    # --- generic introspection (dashboard) --------------------------------

    def _check_known_table(self, table: str) -> None:
        if table not in KNOWN_TABLES:
            raise ValueError(f"unknown table: {table!r}")

    def list_tables(self) -> list[str]:
        return list(KNOWN_TABLES)

    def table_columns(self, table: str) -> list[tuple[str, str]]:
        self._check_known_table(table)
        if self._is_postgres:
            def run(conn):
                cursor = conn.cursor()
                try:
                    cursor.execute(
                        "SELECT column_name, data_type FROM information_schema.columns "
                        "WHERE table_name = %s ORDER BY ordinal_position",
                        (table,),
                    )
                    return cursor.fetchall()
                finally:
                    cursor.close()

            rows = self._pg(run)
            return [(name, dtype) for name, dtype in rows]
        rows = self._conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [(row[1], row[2]) for row in rows]

    def _filter_clause(self, table: str, filters: dict | None) -> tuple[str, list]:
        """Build a parameterized WHERE clause from allowlisted filter keys."""
        filters = filters or {}
        clauses: list[str] = []
        params: list = []

        q = str(filters.get("q") or "").strip()
        if q:
            cols = _Q_COLUMNS[table]
            clauses.append("(" + " OR ".join(f"LOWER({c}) LIKE ?" for c in cols) + ")")
            like = f"%{q.lower()}%"
            params.extend([like] * len(cols))

        block_col = _BLOCK_COLUMNS.get(table)
        if block_col is not None:
            if filters.get("from_block") is not None and filters.get("from_block") != "":
                clauses.append(f"{block_col} >= ?")
                params.append(int(filters["from_block"]))
            if filters.get("to_block") is not None and filters.get("to_block") != "":
                clauses.append(f"{block_col} <= ?")
                params.append(int(filters["to_block"]))

        if table == "identities":
            label = str(filters.get("label") or "").strip()
            if label:
                clauses.append("label = ?")
                params.append(label)
            if filters.get("min_score") is not None and filters.get("min_score") != "":
                clauses.append("score >= ?")
                params.append(int(filters["min_score"]))
            if filters.get("max_score") is not None and filters.get("max_score") != "":
                clauses.append("score <= ?")
                params.append(int(filters["max_score"]))
            if filters.get("bonding_curve") is not None and filters.get("bonding_curve") != "":
                clauses.append("bonding_curve = ?")
                params.append(int(filters["bonding_curve"]))

        if not clauses:
            return "", []
        return " WHERE " + " AND ".join(clauses), params

    def table_row_count(self, table: str, filters: dict | None = None) -> int:
        self._check_known_table(table)
        where, params = self._filter_clause(table, filters)
        rows = self._execute(f"SELECT COUNT(*) FROM {table}{where}", tuple(params))
        return rows[0][0]

    def table_rows(
        self,
        table: str,
        limit: int,
        offset: int,
        filters: dict | None = None,
        sort: str | None = None,
        direction: str | None = None,
    ) -> tuple[list[str], list[tuple]]:
        self._check_known_table(table)
        columns = [name for name, _ in self.table_columns(table)]
        where, params = self._filter_clause(table, filters)
        order_sql, _, _ = resolve_order(table, sort, direction)
        rows = self._execute(
            f"SELECT * FROM {table}{where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            tuple(params) + (limit, offset),
        )
        return columns, [tuple(row) for row in rows]
