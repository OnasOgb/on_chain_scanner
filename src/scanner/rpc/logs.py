"""Adaptive eth_getLogs pagination.

Endpoints cap differently: the public RPC allows any block range but caps
results at 10,000 per query; QuickNode's Discover tier caps the block range at
5. Both surface as an error that means "ask for less", so both trigger a split.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol

from scanner.rpc.client import RpcError

_RANGE_ERROR_MARKERS = ("exceeds limit", "limited to a", "range is too large", "query returned more")


class SupportsCall(Protocol):
    async def call(self, method: str, params: list[Any]) -> Any: ...


def is_range_error(exc: RpcError) -> bool:
    """True when the provider is saying 'ask for a smaller range'."""
    message = exc.message.lower()
    return any(marker in message for marker in _RANGE_ERROR_MARKERS)


async def iter_logs(
    client: SupportsCall,
    *,
    address: str,
    topics: list[str],
    from_block: int,
    to_block: int,
    initial_span: int = 100_000,
) -> AsyncIterator[tuple[int, int, list[dict]]]:
    """Yield (chunk_from, chunk_to, logs) in ascending block order, splitting
    any window the provider refuses. Every block in range is covered once."""
    if initial_span < 1:
        raise ValueError(f"initial_span must be >= 1, got {initial_span}")

    lo = from_block
    span = initial_span

    while lo <= to_block:
        hi = min(lo + span - 1, to_block)
        try:
            logs = await client.call(
                "eth_getLogs",
                [{"address": address, "topics": topics,
                  "fromBlock": hex(lo), "toBlock": hex(hi)}],
            )
        except RpcError as exc:
            if not is_range_error(exc):
                raise
            if hi == lo:
                # A single block exceeds the cap; splitting cannot help.
                raise
            span = max((hi - lo + 1) // 2, 1)
            continue

        yield lo, hi, logs
        lo = hi + 1
        # Grow back gently so one dense window does not pin the span low.
        # Clamp to maintain invariant: span >= 1 always.
        span = max(min(span * 2, initial_span), 1)
