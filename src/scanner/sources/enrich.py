"""Resumable metadata enrich: chain clock, deployers, token name/symbol."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any, Protocol

from scanner.config import Config
from scanner.rpc.client import RpcError
from scanner.rpc.logs import iter_logs
from scanner.sources.backfill import InitializeEvent, parse_initialize
from scanner.store import ZERO_ADDRESS, Store
from scanner.tokens import fetch_token_meta

Progress = Callable[..., None]

_DEPLOYER_CURSOR = "enrich_deployer"
_SAMPLE_MID = 1_000_000
_TX_BATCH = 50
_TX_INFLIGHT = 32
_TOKEN_BATCH = 50
_TOKEN_INFLIGHT = 32


class SupportsQn(Protocol):
    async def block_number(self) -> int: ...
    async def get_block(self, block_number: int, full_txs: bool = False) -> dict[str, Any]: ...
    async def get_transaction(self, tx_hash: str) -> dict[str, Any]: ...
    async def eth_call(self, to: str, data: bytes, block: str = "latest") -> bytes: ...


class SupportsLogs(Protocol):
    async def call(self, method: str, params: list[Any]) -> Any: ...


async def fetch_tx_senders(
    client: SupportsQn,
    tx_hashes: list[str],
    *,
    inflight: int = _TX_INFLIGHT,
) -> dict[str, str]:
    """Resolve `tx.from` for many hashes concurrently (client still rate-limits)."""
    if not tx_hashes:
        return {}
    sem = asyncio.Semaphore(inflight)
    out: dict[str, str] = {}

    async def one(tx_hash: str) -> None:
        async with sem:
            try:
                tx = await client.get_transaction(tx_hash)
                out[tx_hash] = (tx.get("from") or "").lower()
            except RpcError:
                out[tx_hash] = ""

    await asyncio.gather(*[one(h) for h in tx_hashes])
    return out


async def measure_chain_clock(client: SupportsQn, store: Store) -> tuple[float, float]:
    """Sample a few blocks once; persist genesis_unix + block_ms. Resumable."""
    existing_g = store.get_meta("genesis_unix")
    existing_ms = store.get_meta("block_ms")
    if existing_g is not None and existing_ms is not None:
        return float(existing_g), float(existing_ms)

    head = await client.block_number()
    sample_ns = [1]
    if head >= _SAMPLE_MID:
        sample_ns.append(_SAMPLE_MID)
    if head >= 1 and head not in sample_ns:
        sample_ns.append(head)

    samples: list[tuple[int, int]] = []
    for n in sample_ns:
        block = await client.get_block(n)
        samples.append((n, int(block["timestamp"], 16)))

    (n0, t0), (n1, t1) = samples[0], samples[-1]
    if n1 == n0:
        block_s = 0.1
        genesis = float(t0) - n0 * block_s
    else:
        block_s = (t1 - t0) / (n1 - n0)
        genesis = float(t0) - n0 * block_s
    block_ms = block_s * 1000.0

    store.set_meta("genesis_unix", repr(genesis))
    store.set_meta("block_ms", repr(block_ms))
    return genesis, block_ms


async def enrich_deployers(
    *,
    logs_client: SupportsLogs,
    qn_client: SupportsQn,
    store: Store,
    config: Config,
    head: int,
    progress: Progress | None = None,
    tokens_done: int = 0,
) -> int:
    """Re-walk Initialize logs; fill tx_hash + deployer. Cursor: enrich_deployer."""
    start = store.get_cursor(_DEPLOYER_CURSOR)
    have_deployer = store.pool_ids_with_deployer()
    updated = 0
    if progress is not None:
        progress(start, updated, tokens_done, total=head, phase="deployers")
    async for chunk_from, chunk_to, logs in iter_logs(
        logs_client,
        address=config.pool_manager,
        topics=[config.initialize_topic],
        from_block=start,
        to_block=head,
    ):
        if progress is not None:
            progress(chunk_from, updated, tokens_done, total=head, phase="deployers")
        pending_by_id: dict[str, InitializeEvent] = {}
        last_block = chunk_from
        for log in logs:
            event = parse_initialize(log)
            last_block = event.block_number
            pool_id = event.pool_id.lower()
            if pool_id in have_deployer:
                continue
            pending_by_id[pool_id] = event
        pending = list(pending_by_id.values())
        hashes = list(dict.fromkeys(event.tx_hash for event in pending if event.tx_hash))
        senders: dict[str, str] = {}
        for i in range(0, len(hashes), _TX_BATCH):
            batch = hashes[i : i + _TX_BATCH]
            senders.update(await fetch_tx_senders(qn_client, batch))
            if progress is not None:
                progress(
                    last_block,
                    updated + i + len(batch),
                    tokens_done,
                    total=head,
                    phase="deployers",
                )
        rows = []
        for event in pending:
            deployer = senders.get(event.tx_hash, "") if event.tx_hash else ""
            rows.append((
                event.pool_id, event.hooks, event.currency0, event.currency1,
                event.block_number, None, deployer, event.tx_hash,
            ))
            if deployer:
                have_deployer.add(event.pool_id.lower())
        store.record_pools(rows)
        updated += len(pending)
        store.commit()
        store.set_cursor(_DEPLOYER_CURSOR, chunk_to)
        if progress is not None:
            progress(chunk_to, updated, tokens_done, total=head, phase="deployers")
    store.set_cursor(_DEPLOYER_CURSOR, head)
    return updated


async def enrich_tokens(
    *,
    qn_client: SupportsQn,
    store: Store,
    progress: Progress | None = None,
    deployers: int = 0,
    last_block: int = 0,
) -> int:
    """Fetch name/symbol once per distinct currency not already in tokens."""
    unknown = store.unknown_currencies()
    need_native = not store.known_token(ZERO_ADDRESS)
    total = int(need_native) + len(unknown)
    done = 0
    if progress is not None:
        progress(last_block, deployers, done, total=total, phase="tokens")

    if need_native:
        name, symbol, ok = await fetch_token_meta(qn_client, ZERO_ADDRESS)
        store.upsert_token(ZERO_ADDRESS, name, symbol, ok)
        done += 1
        store.commit()
        if progress is not None:
            progress(last_block, deployers, done, total=total, phase="tokens")

    sem = asyncio.Semaphore(_TOKEN_INFLIGHT)

    async def one(address: str) -> tuple[str, str, str, int]:
        async with sem:
            name, symbol, ok = await fetch_token_meta(qn_client, address)
            return address, name, symbol, ok

    for i in range(0, len(unknown), _TOKEN_BATCH):
        batch = unknown[i : i + _TOKEN_BATCH]
        results = await asyncio.gather(*[one(address) for address in batch])
        for address, name, symbol, ok in results:
            store.upsert_token(address, name, symbol, ok)
            done += 1
        store.commit()
        if progress is not None:
            progress(last_block, deployers, done, total=total, phase="tokens")
    if progress is not None:
        progress(last_block, deployers, done, total=total, phase="tokens")
    return done


async def run_enrich(
    *,
    logs_client: SupportsLogs,
    qn_client: SupportsQn,
    store: Store,
    config: Config,
    progress: Progress | None = None,
) -> dict[str, int | float]:
    """Phase A clock, Phase B deployers, Phase C tokens. Resumable."""
    genesis, block_ms = await measure_chain_clock(qn_client, store)
    head = await qn_client.block_number()
    deployers = await enrich_deployers(
        logs_client=logs_client,
        qn_client=qn_client,
        store=store,
        config=config,
        head=head,
        progress=progress,
    )
    last_block = store.get_cursor(_DEPLOYER_CURSOR)
    tokens = await enrich_tokens(
        qn_client=qn_client,
        store=store,
        progress=progress,
        deployers=deployers,
        last_block=last_block,
    )
    return {
        "deployers": deployers,
        "tokens": tokens,
        "genesis_unix": genesis,
        "block_ms": block_ms,
    }
