"""SQLite or PostgreSQL persistence.

Identity is (length, digest), so many contract addresses collapse onto one
launchpad identity — the point of skeleton normalization.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

try:
    import psycopg2
    import psycopg2.extras
except ImportError:
    psycopg2 = None

from scanner.classifier.score import Label, Verdict
from scanner.classifier.skeleton import Identity

SCHEMA = """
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
    block_number INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pools_hook ON pools (hook);

CREATE TABLE IF NOT EXISTS cursors (
    name         TEXT    PRIMARY KEY,
    block_number INTEGER NOT NULL
);
"""

KNOWN_TABLES = ("contracts", "identities", "pools", "cursors")


class Store:
    def __init__(self, db_path: Path | str | None) -> None:
        self._is_postgres = False

        if db_path is None:
            # check_same_thread=False allows SQLite to be used from FastAPI's async thread pool
            self._conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._conn.execute("PRAGMA journal_mode=WAL")
        elif isinstance(db_path, str) and db_path.startswith("postgresql://"):
            if psycopg2 is None:
                raise ImportError("psycopg2 required for PostgreSQL; install with: uv pip install psycopg2-binary")
            self._is_postgres = True
            self._conn = psycopg2.connect(db_path)
        else:
            # check_same_thread=False allows SQLite to be used from FastAPI's async thread pool
            self._conn = sqlite3.connect(
                db_path if isinstance(db_path, Path) else Path(db_path),
                check_same_thread=False,
            )
            self._conn.execute("PRAGMA journal_mode=WAL")

    def create_schema(self) -> None:
        if self._is_postgres:
            cursor = self._conn.cursor()
            cursor.execute(SCHEMA)
            self._conn.commit()
            cursor.close()
        else:
            self._conn.executescript(SCHEMA)
            self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def commit(self) -> None:
        self._conn.commit()

    def _execute(self, sql: str, params: tuple = ()) -> list:
        """Execute SQL, converting SQLite ? placeholders to PostgreSQL %s if needed."""
        if self._is_postgres:
            cursor = self._conn.cursor()
            cursor.execute(sql.replace("?", "%s"), params)
            rows = cursor.fetchall()
            cursor.close()
            return rows
        else:
            return self._conn.execute(sql, params).fetchall()

    # --- cursors ---------------------------------------------------------

    def get_cursor(self, name: str) -> int:
        if self._is_postgres:
            cursor = self._conn.cursor()
            cursor.execute("SELECT block_number FROM cursors WHERE name = %s", (name,))
            row = cursor.fetchone()
            cursor.close()
        else:
            row = self._conn.execute(
                "SELECT block_number FROM cursors WHERE name = ?", (name,)
            ).fetchone()
        return row[0] if row else 0

    def set_cursor(self, name: str, block_number: int) -> None:
        if self._is_postgres:
            cursor = self._conn.cursor()
            cursor.execute(
                "INSERT INTO cursors (name, block_number) VALUES (%s, %s) "
                "ON CONFLICT(name) DO UPDATE SET block_number = excluded.block_number",
                (name, block_number),
            )
            self._conn.commit()
            cursor.close()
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
            cursor = self._conn.cursor()
            cursor.execute(
                "INSERT INTO contracts (address, length, digest, first_seen_block) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT(address) DO NOTHING",
                (address.lower(), identity.length, identity.digest, block_number),
            )
            cursor.close()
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
            cursor = self._conn.cursor()
            cursor.execute(
                "INSERT INTO identities (length, digest, label, score, permissions, "
                "bonding_curve, reasons) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT(length, digest) DO UPDATE SET "
                "label = excluded.label, score = excluded.score, permissions = excluded.permissions, "
                "bonding_curve = excluded.bonding_curve, reasons = excluded.reasons",
                params,
            )
            cursor.close()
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
        self, pool_id: str, hook: str, currency0: str, currency1: str, block_number: int
    ) -> None:
        """Record a liquidity pool.

        Note: Callers must call commit() to persist writes to disk.
        """
        params = (pool_id.lower(), hook.lower(), currency0.lower(), currency1.lower(), block_number)
        if self._is_postgres:
            cursor = self._conn.cursor()
            cursor.execute(
                "INSERT INTO pools (pool_id, hook, currency0, currency1, block_number) "
                "VALUES (%s, %s, %s, %s, %s) ON CONFLICT(pool_id) DO NOTHING",
                params,
            )
            cursor.close()
        else:
            self._conn.execute(
                "INSERT INTO pools (pool_id, hook, currency0, currency1, block_number) "
                "VALUES (?, ?, ?, ?, ?) ON CONFLICT(pool_id) DO NOTHING",
                params,
            )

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
