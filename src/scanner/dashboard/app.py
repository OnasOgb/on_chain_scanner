"""FastAPI app exposing read-only dataset browsing for the dashboard."""

from __future__ import annotations

from scanner.store import Store


def create_app(store: Store) -> FastAPI:
    from fastapi import FastAPI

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
