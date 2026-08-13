"""FastAPI app exposing read-only dataset browsing for the dashboard."""

from __future__ import annotations

from pathlib import Path

from scanner.store import KNOWN_TABLES, Store, resolve_order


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
    def table_rows(
        table: str,
        limit: int = Query(50, ge=1, le=200),
        offset: int = Query(0, ge=0),
        q: str | None = None,
        label: str | None = None,
        min_score: int | None = None,
        max_score: int | None = None,
        bonding_curve: int | None = Query(default=None, ge=0, le=1),
        from_block: int | None = Query(default=None, ge=0),
        to_block: int | None = Query(default=None, ge=0),
        sort: str | None = None,
        order: str | None = Query(default=None, pattern="^(asc|desc)$"),
    ) -> dict:
        if table not in KNOWN_TABLES:
            raise HTTPException(status_code=404, detail=f"unknown table: {table}")
        filters = {
            "q": q,
            "label": label,
            "min_score": min_score,
            "max_score": max_score,
            "bonding_curve": bonding_curve,
            "from_block": from_block,
            "to_block": to_block,
        }
        try:
            _, sort_col, sort_dir = resolve_order(table, sort, order)
            if table == "pools":
                columns, rows = store.pool_dashboard_rows(
                    limit=limit,
                    offset=offset,
                    filters=filters,
                    sort=sort,
                    direction=order,
                )
                total = store.pool_dashboard_count(filters=filters)
            else:
                columns, rows = store.table_rows(
                    table,
                    limit=limit,
                    offset=offset,
                    filters=filters,
                    sort=sort,
                    direction=order,
                )
                total = store.table_row_count(table, filters=filters)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        return {
            "columns": columns,
            "rows": rows,
            "total": total,
            "sort": sort_col,
            "order": sort_dir,
        }

    return app
