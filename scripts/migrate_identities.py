#!/usr/bin/env python3
"""Migrate identity data from SQLite to PostgreSQL (Neon)."""

import sys
from pathlib import Path

try:
    import psycopg2
except ImportError:
    print("psycopg2 required: uv pip install psycopg2-binary")
    sys.exit(1)

import sqlite3


def migrate_identities(sqlite_path: str | Path, postgres_url: str) -> None:
    """Copy all identities from SQLite database to PostgreSQL database."""
    sqlite_path = Path(sqlite_path)

    if not sqlite_path.exists():
        print(f"Error: SQLite database not found at {sqlite_path}")
        sys.exit(1)

    print(f"Connecting to SQLite: {sqlite_path}")
    sqlite_conn = sqlite3.connect(sqlite_path)
    sqlite_cursor = sqlite_conn.cursor()

    # Fetch all identities from SQLite
    sqlite_cursor.execute(
        "SELECT length, digest, label, score, permissions, bonding_curve, reasons FROM identities"
    )
    identities = sqlite_cursor.fetchall()
    sqlite_conn.close()

    if not identities:
        print("No identities found in SQLite database.")
        return

    print(f"Found {len(identities)} identity(ies) in SQLite")

    print(f"\nConnecting to PostgreSQL: {postgres_url.split('@')[1] if '@' in postgres_url else postgres_url}")
    postgres_conn = psycopg2.connect(postgres_url)
    postgres_cursor = postgres_conn.cursor()

    # Create schema if needed
    postgres_cursor.execute("""
        CREATE TABLE IF NOT EXISTS identities (
            length       INTEGER NOT NULL,
            digest       TEXT    NOT NULL,
            label        TEXT    NOT NULL,
            score        INTEGER NOT NULL,
            permissions  INTEGER DEFAULT 0,
            bonding_curve INTEGER DEFAULT 0,
            reasons      TEXT,
            PRIMARY KEY (length, digest)
        )
    """)
    postgres_conn.commit()

    # Insert identities with upsert (ON CONFLICT)
    for length, digest, label, score, permissions, bonding_curve, reasons in identities:
        postgres_cursor.execute(
            "INSERT INTO identities (length, digest, label, score, permissions, bonding_curve, reasons) "
            "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT(length, digest) DO NOTHING",
            (length, digest, label, score, permissions, bonding_curve, reasons),
        )

    postgres_conn.commit()
    postgres_cursor.close()
    postgres_conn.close()

    print(f"✓ Successfully migrated {len(identities)} identity(ies) to PostgreSQL")


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python scripts/migrate_identities.py <sqlite_path> <postgres_url>")
        print("\nExample:")
        print("  python scripts/migrate_identities.py scanner.db postgresql://user:pass@host/dbname")
        sys.exit(1)

    sqlite_path = sys.argv[1]
    postgres_url = sys.argv[2]

    migrate_identities(sqlite_path, postgres_url)
