"""Log-driven backfill.

Scanning every block is not viable: 32.34M blocks at 100ms. PoolManager's
Initialize event carries poolId, both currencies, and the hook address, so one
paginated log scan reconstructs every pool and every hook that has ever
existed. Roughly 270k events across history.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from scanner.classifier.score import classify
from scanner.classifier.skeleton import identity
from scanner.config import Config
from scanner.rpc.client import RpcError
from scanner.rpc.logs import iter_logs
from scanner.store import Store
from scanner.tokens import fetch_token_meta

ZERO_ADDRESS = "0x" + "00" * 20
_CURSOR = "backfill"
_WORD = 64  # hex chars per 32-byte word
_INT24_SIGN_BIT = 1 << 23
_INT24_RANGE = 1 << 24


class SupportsGetCode(Protocol):
    async def get_code(self, address: str) -> bytes: ...


@dataclass(frozen=True)
class InitializeEvent:
    pool_id: str
    currency0: str
    currency1: str
    fee: int
    tick_spacing: int
    hooks: str
    block_number: int
    tx_hash: str = ""


def _word(data: str, index: int) -> str:
    return data[index * _WORD : (index + 1) * _WORD]


def _as_address(word: str) -> str:
    return "0x" + word[-40:]


def _as_int24(word: str) -> int:
    value = int(word, 16) % _INT24_RANGE
    return value - _INT24_RANGE if value & _INT24_SIGN_BIT else value


def parse_initialize(log: dict[str, Any]) -> InitializeEvent:
    """Decode PoolManager's Initialize: three indexed topics (poolId,
    currency0, currency1) then five data words (fee, tickSpacing, hooks,
    sqrtPriceX96, tick)."""
    data = log["data"].removeprefix("0x")
    return InitializeEvent(
        pool_id=log["topics"][1],
        currency0=_as_address(log["topics"][2]),
        currency1=_as_address(log["topics"][3]),
        fee=int(_word(data, 0), 16),
        tick_spacing=_as_int24(_word(data, 1)),
        hooks=_as_address(_word(data, 2)),
        block_number=int(log["blockNumber"], 16),
        tx_hash=(log.get("transactionHash") or "").lower(),
    )


async def run_backfill(
    *,
    logs_client: Any,
    code_client: SupportsGetCode,
    store: Store,
    config: Config,
    head: int,
    progress: Callable[[int, int, int], None] | None = None,
) -> dict[str, int]:
    """Scan Initialize logs from the stored cursor to `head`, recording pools
    and classifying every distinct hook exactly once. Resumable: the cursor
    advances per chunk, so an interrupted run continues where it stopped."""
    start = store.get_cursor(_CURSOR)
    pools = 0
    contracts = 0

    async for chunk_from, chunk_to, logs in iter_logs(
        logs_client,
        address=config.pool_manager,
        topics=[config.initialize_topic],
        from_block=start,
        to_block=head,
    ):
        for log in logs:
            event = parse_initialize(log)
            deployer = ""
            if event.tx_hash and hasattr(code_client, "get_transaction"):
                try:
                    tx = await code_client.get_transaction(event.tx_hash)
                    deployer = (tx.get("from") or "").lower()
                except RpcError:
                    deployer = ""
            store.record_pool(
                event.pool_id, event.hooks, event.currency0, event.currency1,
                event.block_number, deployer=deployer or None, tx_hash=event.tx_hash or None,
            )
            pools += 1

            if hasattr(code_client, "eth_call"):
                for currency in (event.currency0, event.currency1):
                    if store.known_token(currency):
                        continue
                    name, symbol, ok = await fetch_token_meta(code_client, currency)
                    store.upsert_token(currency, name, symbol, ok)

            if event.hooks == ZERO_ADDRESS or store.known_contract(event.hooks):
                continue

            code = await code_client.get_code(event.hooks)
            ident = identity(code)
            store.record_contract(event.hooks, ident, event.block_number)
            store.record_verdict(
                classify(code, event.hooks, observed_as_hook=True, config=config)
            )
            contracts += 1

        store.commit()
        store.set_cursor(_CURSOR, chunk_to)
        if progress is not None:
            progress(chunk_to, pools, contracts)

    store.set_cursor(_CURSOR, head)
    return {"pools": pools, "contracts": contracts}
