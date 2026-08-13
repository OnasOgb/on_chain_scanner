"""Command line entry points."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from scanner.calibrate import build_report, format_report, report_passes
from scanner.config import Config, resolve_db_path
from scanner.rpc.client import JsonRpcClient
from scanner.sources.backfill import run_backfill
from scanner.store import Store


async def _backfill(config: Config) -> int:
    store = Store(config.db_path)
    store.create_schema()

    # Endpoint split is deliberate and measured: the public RPC allows any
    # block range (10k-result cap), QuickNode caps getLogs at 5 blocks.
    logs_client = JsonRpcClient(config.public_rpc, max_rps=2.0)
    code_client = JsonRpcClient(config.quicknode_https, max_rps=25.0)

    def progress(block: int, pools: int, contracts: int) -> None:
        print(f"  block {block:,}  pools={pools:,}  contracts={contracts:,}", flush=True)

    try:
        head = await code_client.block_number()
        print(f"backfilling to head {head:,}")
        stats = await run_backfill(
            logs_client=logs_client, code_client=code_client,
            store=store, config=config, head=head, progress=progress,
        )
        print(f"done: {stats['pools']:,} pools, {stats['contracts']:,} contracts")
    finally:
        await logs_client.aclose()
        await code_client.aclose()
        store.close()
    return 0


def _calibrate(config: Config) -> int:
    store = Store(config.db_path)
    store.create_schema()
    try:
        report = build_report(store, limit=10)
        print(format_report(report))
        return 0 if report_passes(report) else 1
    finally:
        store.close()


def _load_dashboard_app(store: Store):
    import uvicorn

    from scanner.dashboard.app import create_app

    return uvicorn, create_app(store)


def _dashboard(db_path: Path | str, port: int) -> int:
    store = Store(db_path)
    store.create_schema()
    try:
        try:
            uvicorn, app = _load_dashboard_app(store)
        except ImportError:
            print(
                "fastapi/uvicorn are required for the dashboard. Install with: "
                "uv pip install -e '.[dashboard]'",
                file=sys.stderr,
            )
            return 1
        uvicorn.run(app, host="127.0.0.1", port=port)
        return 0
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scanner")
    parser.add_argument(
        "--db",
        default=os.getenv("DATABASE_URL"),
        help="SQLite path or PostgreSQL connection string (defaults to DATABASE_URL env var)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backfill", help="scan Initialize logs from genesis to head")
    sub.add_parser("calibrate", help="run the Phase 2 gate; exit 1 on failure")
    dashboard_parser = sub.add_parser(
        "dashboard", help="serve a read-only data browser on localhost"
    )
    dashboard_parser.add_argument(
        "--port", type=int, default=8000, help="port to serve the dashboard on (default: 8000)"
    )

    args = parser.parse_args(argv)

    if args.command == "dashboard":
        return _dashboard(resolve_db_path(args.db), args.port)

    config = Config.load(db_path=args.db)
    if args.command == "backfill":
        return asyncio.run(_backfill(config))
    return _calibrate(config)


if __name__ == "__main__":
    sys.exit(main())
