#!/usr/bin/env python3
"""Migrate pool data from SQLite to PostgreSQL (Neon)."""

import sys
from pathlib import Path

try:
    import psycopg2
except ImportError:
    print("psycopg2 required: uv pip install psycopg2-binary")
    sys.exit(1)

import sqlite3


def migrate_pools(sqlite_path: str | Path, postgres_url: str) -> None:
    """Copy all pools from SQLite database to PostgreSQL database."""
    sqlite_path = Path(sqlite_path)

    if not sqlite_path.exists():
        print(f"Error: SQLite database not found at {sqlite_path}")
        sys.exit(1)

    print(f"Connecting to SQLite: {sqlite_path}")
    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_cursor = sqlite_conn.cursor()

    # Fetch all pools from SQLite
    sqlite_cursor.execute(
        "SELECT pool_id, hook, currency0, currency1, block_number FROM pools"
    )
    pools = sqlite_cursor.fetchall()
    sqlite_conn.close()

    if not pools:
        print("No pools found in SQLite database.")
        return

    print(f"Found {len(pools)} pool(s) in SQLite")

    print(f"\nConnecting to PostgreSQL: {postgres_url.split('@')[1] if '@' in postgres_url else postgres_url}")
    postgres_conn = psycopg2.connect(postgres_url)
    postgres_cursor = postgres_conn.cursor()

    # Create schema if needed
    postgres_cursor.execute("""
        CREATE TABLE IF NOT EXISTS pools (
            pool_id      TEXT    PRIMARY KEY,
            hook         TEXT    NOT NULL,
            currency0    TEXT    NOT NULL,
            currency1    TEXT    NOT NULL,
            block_number INTEGER NOT NULL
        )
    """)
    postgres_cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_pools_hook ON pools (hook)
    """)
    postgres_conn.commit()

    # Batch insert pools with upsert (ON CONFLICT)
    batch_size = 1000
    for i in range(0, len(pools), batch_size):
        batch = pools[i : i + batch_size]
        args = ",".join(
            postgres_cursor.mogrify(
                "(%s, %s, %s, %s, %s)",
                (pool_id, hook, currency0, currency1, block_number),
            ).decode()
            for pool_id, hook, currency0, currency1, block_number in batch
        )
        postgres_cursor.execute(
            f"INSERT INTO pools (pool_id, hook, currency0, currency1, block_number) "
            f"VALUES {args} ON CONFLICT(pool_id) DO NOTHING"
        )
        postgres_conn.commit()
        print(f"  Migrated {min(i + batch_size, len(pools))}/{len(pools)} pools")
    postgres_cursor.close()
    postgres_conn.close()

    print(f"✓ Successfully migrated {len(pools)} pool(s) to PostgreSQL")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python scripts/migrate_pools.py <sqlite_path> <postgres_url>")
        print("\nExample:")
        print("  python scripts/migrate_pools.py scanner.db postgresql://user:pass@host/dbname")
        sys.exit(1)

    sqlite_path = sys.argv[1]
    postgres_url = sys.argv[2]

    migrate_pools(sqlite_path, postgres_url)
