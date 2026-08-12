#!/usr/bin/env python3
"""Migrate contract data from SQLite to PostgreSQL (Neon)."""

import sys
from pathlib import Path

try:
    import psycopg2
except ImportError:
    print("psycopg2 required: uv pip install psycopg2-binary")
    sys.exit(1)

import sqlite3


def migrate_contracts(sqlite_path: str | Path, postgres_url: str) -> None:
    """Copy all contracts from SQLite database to PostgreSQL database."""
    sqlite_path = Path(sqlite_path)

    if not sqlite_path.exists():
        print(f"Error: SQLite database not found at {sqlite_path}")
        sys.exit(1)

    print(f"Connecting to SQLite: {sqlite_path}")
    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_cursor = sqlite_conn.cursor()

    # Fetch all contracts from SQLite
    sqlite_cursor.execute(
        "SELECT address, length, digest, first_seen_block FROM contracts"
    )
    contracts = sqlite_cursor.fetchall()
    sqlite_conn.close()

    if not contracts:
        print("No contracts found in SQLite database.")
        return

    print(f"Found {len(contracts)} contract(s) in SQLite")

    print(f"\nConnecting to PostgreSQL: {postgres_url.split('@')[1] if '@' in postgres_url else postgres_url}")
    postgres_conn = psycopg2.connect(postgres_url)
    postgres_cursor = postgres_conn.cursor()

    # Create schema if needed
    postgres_cursor.execute("""
        CREATE TABLE IF NOT EXISTS contracts (
            address          TEXT    PRIMARY KEY,
            length           INTEGER NOT NULL,
            digest           TEXT    NOT NULL,
            first_seen_block INTEGER NOT NULL
        )
    """)
    postgres_cursor.execute("""
        CREATE INDEX IF NOT EXISTS idx_contracts_identity ON contracts (length, digest)
    """)
    postgres_conn.commit()

    # Insert contracts with upsert (ON CONFLICT)
    for address, length, digest, first_seen_block in contracts:
        postgres_cursor.execute(
            "INSERT INTO contracts (address, length, digest, first_seen_block) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT(address) DO NOTHING",
            (address.lower(), length, digest, first_seen_block),
        )

    postgres_conn.commit()
    postgres_cursor.close()
    postgres_conn.close()

    print(f"✓ Successfully migrated {len(contracts)} contract(s) to PostgreSQL")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python scripts/migrate_contracts.py <sqlite_path> <postgres_url>")
        print("\nExample:")
        print("  python scripts/migrate_contracts.py scanner.db postgresql://user:pass@host/dbname")
        sys.exit(1)

    sqlite_path = sys.argv[1]
    postgres_url = sys.argv[2]

    migrate_contracts(sqlite_path, postgres_url)
