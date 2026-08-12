#!/usr/bin/env python3
"""Migrate cursor data from SQLite to PostgreSQL (Neon)."""

import sys
from pathlib import Path

try:
    import psycopg2
except ImportError:
    print("psycopg2 required: uv pip install psycopg2-binary")
    sys.exit(1)

import sqlite3


def migrate_cursors(sqlite_path: str | Path, postgres_url: str) -> None:
    """Copy all cursors from SQLite database to PostgreSQL database."""
    sqlite_path = Path(sqlite_path)

    if not sqlite_path.exists():
        print(f"Error: SQLite database not found at {sqlite_path}")
        sys.exit(1)

    print(f"Connecting to SQLite: {sqlite_path}")
    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_cursor = sqlite_conn.cursor()

    # Fetch all cursors from SQLite
    sqlite_cursor.execute("SELECT name, block_number FROM cursors")
    cursors = sqlite_cursor.fetchall()
    sqlite_conn.close()

    if not cursors:
        print("No cursors found in SQLite database.")
        return

    print(f"Found {len(cursors)} cursor(s) in SQLite")
    for name, block_number in cursors:
        print(f"  {name}: {block_number}")

    print(f"\nConnecting to PostgreSQL: {postgres_url.split('@')[1] if '@' in postgres_url else postgres_url}")
    postgres_conn = psycopg2.connect(postgres_url)
    postgres_cursor = postgres_conn.cursor()

    # Create schema if needed
    postgres_cursor.execute("""
        CREATE TABLE IF NOT EXISTS cursors (
            name         TEXT    PRIMARY KEY,
            block_number INTEGER NOT NULL
        )
    """)
    postgres_conn.commit()

    # Insert cursors with upsert (ON CONFLICT)
    for name, block_number in cursors:
        postgres_cursor.execute(
            "INSERT INTO cursors (name, block_number) VALUES (%s, %s) "
            "ON CONFLICT(name) DO UPDATE SET block_number = excluded.block_number",
            (name, block_number),
        )

    postgres_conn.commit()
    postgres_cursor.close()
    postgres_conn.close()

    print(f"\n✓ Successfully migrated {len(cursors)} cursor(s) to PostgreSQL")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python scripts/migrate_cursors.py <sqlite_path> <postgres_url>")
        print("\nExample:")
        print("  python scripts/migrate_cursors.py scanner.db postgresql://user:pass@host/dbname")
        sys.exit(1)

    sqlite_path = sys.argv[1]
    postgres_url = sys.argv[2]

    migrate_cursors(sqlite_path, postgres_url)
