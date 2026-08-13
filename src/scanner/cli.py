"""Command line entry points."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

from scanner.calibrate import build_report, format_report, report_passes
from scanner.config import Config, resolve_db_path
from scanner.progress import emit_progress, finish_progress, format_bar, format_duration
from scanner.rpc.client import JsonRpcClient
from scanner.sources.backfill import run_backfill
from scanner.sources.enrich import run_enrich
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


async def _enrich(config: Config) -> int:
    print("enriching pool deployers, token metadata, and chain clock", flush=True)
    print("  opening store / ensuring schema ...", flush=True)
    store = Store(config.db_path)
    store.create_schema()

    logs_client = JsonRpcClient(config.public_rpc, max_rps=2.0)
    qn_client = JsonRpcClient(config.quicknode_https, max_rps=25.0)

    start_block = store.get_cursor("enrich_deployer")
    clock_ms = store.get_meta("block_ms")
    if clock_ms is None:
        print("  measuring chain clock (3 getBlock samples) ...", flush=True)
    else:
        print(f"  chain clock ready (block_ms={clock_ms})", flush=True)
    print(
        f"  deployer cursor {start_block:,}; pipelined QuickNode getTransaction @ 25 rps ...",
        flush=True,
    )
    started = time.monotonic()
    token_started: float | None = None

    def progress(
        block: int,
        deployers: int,
        tokens: int,
        total: int | None = None,
        phase: str = "deployers",
    ) -> None:
        nonlocal token_started
        denom = total if total is not None else 0
        if phase == "tokens":
            if token_started is None:
                token_started = time.monotonic()
            elapsed = time.monotonic() - token_started
            bar = format_bar(tokens, denom)
            extra = f"tokens {tokens:,}/{denom:,}  deployers={deployers:,}"
            done_delta, remaining = tokens, max(denom - tokens, 0)
        else:
            elapsed = time.monotonic() - started
            bar = format_bar(block, denom)
            extra = f"block {block:,}/{denom:,}  deployers={deployers:,}"
            done_delta = max(block - start_block, 0)
            remaining = max(denom - block, 0)
        timing = f"  {format_duration(elapsed)}"
        if done_delta > 0 and remaining > 0:
            timing += f"  ETA {format_duration(remaining * elapsed / done_delta)}"
        emit_progress(f"  {bar}  {extra}{timing}")

    try:
        stats = await run_enrich(
            logs_client=logs_client,
            qn_client=qn_client,
            store=store,
            config=config,
            progress=progress,
        )
        finish_progress()
        print(
            f"done: {stats['deployers']:,} deployers, {stats['tokens']:,} tokens, "
            f"genesis_unix={stats['genesis_unix']}, block_ms={stats['block_ms']}"
        )
    finally:
        await logs_client.aclose()
        await qn_client.aclose()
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
    if isinstance(db_path, str) and db_path.startswith("postgresql://"):
        print("store: postgres (DATABASE_URL)", flush=True)
    else:
        print(f"store: sqlite ({db_path})", flush=True)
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
    # Dashboard never calls Config.load(), so dotenv must be loaded here or
    # DATABASE_URL in .env is ignored and we silently serve empty scanner.db.
    load_dotenv()
    parser = argparse.ArgumentParser(prog="scanner")
    parser.add_argument(
        "--db",
        default=os.getenv("DATABASE_URL"),
        help="SQLite path or PostgreSQL connection string (defaults to DATABASE_URL env var)",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backfill", help="scan Initialize logs from genesis to head")
    sub.add_parser(
        "enrich",
        help="backfill pool deployer, ERC-20 name/symbol, and created-at clock",
    )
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
    if args.command == "enrich":
        return asyncio.run(_enrich(config))
    return _calibrate(config)


if __name__ == "__main__":
    sys.exit(main())
