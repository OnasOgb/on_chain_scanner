"""FastAPI app exposing read-only dataset browsing for the dashboard."""

from __future__ import annotations

from pathlib import Path

from scanner.store import Store


STATIC_DIR = Path(__file__).parent / "static"


def create_app(store: Store) -> FastAPI:
    from fastapi import FastAPI, HTTPException, Query
    from fastapi.responses import FileResponse

    app = FastAPI()

    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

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

    @app.get("/api/tables/{table}/rows")
    def table_rows(table: str, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)) -> dict:
        try:
            columns, rows = store.table_rows(table, limit=limit, offset=offset)
            total = store.table_row_count(table)
        except ValueError:
            raise HTTPException(status_code=404, detail=f"unknown table: {table}")
        return {"columns": columns, "rows": rows, "total": total}

    return app
