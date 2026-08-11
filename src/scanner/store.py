"""SQLite persistence.

Identity is (length, digest), so many contract addresses collapse onto one
launchpad identity — the point of skeleton normalization.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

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


class Store:
    def __init__(self, db_path: Path) -> None:
        self._conn = sqlite3.connect(db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")

    def create_schema(self) -> None:
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def commit(self) -> None:
        self._conn.commit()

    # --- cursors ---------------------------------------------------------

    def get_cursor(self, name: str) -> int:
        row = self._conn.execute(
            "SELECT block_number FROM cursors WHERE name = ?", (name,)
        ).fetchone()
        return row[0] if row else 0

    def set_cursor(self, name: str, block_number: int) -> None:
        self._conn.execute(
            "INSERT INTO cursors (name, block_number) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET block_number = excluded.block_number",
            (name, block_number),
        )
        self._conn.commit()

    # --- contracts and identities ---------------------------------------

    def known_contract(self, address: str) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM contracts WHERE address = ?", (address.lower(),)
            ).fetchone()
            is not None
        )

    def record_contract(self, address: str, identity: Identity, block_number: int) -> None:
        """Record a contract address mapped to an identity.

        Note: Callers must call commit() to persist writes to disk.
        """
        self._conn.execute(
            "INSERT INTO contracts (address, length, digest, first_seen_block) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(address) DO NOTHING",
            (address.lower(), identity.length, identity.digest, block_number),
        )

    def record_verdict(self, verdict: Verdict) -> None:
        """Record a computed verdict for an identity.

        Note: Callers must call commit() to persist writes to disk.
        """
        self._conn.execute(
            "INSERT INTO identities (length, digest, label, score, permissions, "
            "bonding_curve, reasons) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(length, digest) DO UPDATE SET "
            "label = excluded.label, score = excluded.score, permissions = excluded.permissions, "
            "bonding_curve = excluded.bonding_curve, reasons = excluded.reasons",
            (
                verdict.identity.length,
                verdict.identity.digest,
                str(verdict.label),
                verdict.score,
                int(verdict.signals.permissions),
                int(verdict.signals.bonding_curve),
                ",".join(verdict.reasons),
            ),
        )

    def verdict_for(self, identity: Identity) -> tuple[Label, int] | None:
        row = self._conn.execute(
            "SELECT label, score FROM identities WHERE length = ? AND digest = ?",
            (identity.length, identity.digest),
        ).fetchone()
        return (Label(row[0]), row[1]) if row else None

    # --- pools -----------------------------------------------------------

    def record_pool(
        self, pool_id: str, hook: str, currency0: str, currency1: str, block_number: int
    ) -> None:
        """Record a liquidity pool.

        Note: Callers must call commit() to persist writes to disk.
        """
        self._conn.execute(
            "INSERT INTO pools (pool_id, hook, currency0, currency1, block_number) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(pool_id) DO NOTHING",
            (pool_id.lower(), hook.lower(), currency0.lower(), currency1.lower(), block_number),
        )

    def top_hooks_by_pool_count(self, limit: int) -> list[tuple[str, int]]:
        return [
            (row[0], row[1])
            for row in self._conn.execute(
                "SELECT hook, COUNT(*) AS n FROM pools "
                "WHERE hook != ? GROUP BY hook ORDER BY n DESC, hook ASC LIMIT ?",
                ("0x" + "00" * 20, limit),
            )
        ]

    def label_for_address(self, address: str) -> Label | None:
        row = self._conn.execute(
            "SELECT i.label FROM contracts c "
            "JOIN identities i ON i.length = c.length AND i.digest = c.digest "
            "WHERE c.address = ?",
            (address.lower(),),
        ).fetchone()
        return Label(row[0]) if row else None

    def label_counts(self) -> dict[str, int]:
        return {
            row[0]: row[1]
            for row in self._conn.execute(
                "SELECT label, COUNT(*) FROM identities GROUP BY label"
            )
        }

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
        rows = self._conn.execute(
            "SELECT length, digest, address FROM contracts ORDER BY length, digest, address"
        ).fetchall()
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
        contracts = self._conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
        identities = self._conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT length, digest FROM contracts)"
        ).fetchone()[0]
        pools = self._conn.execute("SELECT COUNT(*) FROM pools").fetchone()[0]
        return {"contracts": contracts, "identities": identities, "pools": pools}
