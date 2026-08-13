"""ERC-20 name/symbol decode and fetch."""

from __future__ import annotations

import asyncio
from typing import Protocol

from scanner.rpc.client import RpcError
from scanner.store import ZERO_ADDRESS

NAME_SELECTOR = bytes.fromhex("06fdde03")
SYMBOL_SELECTOR = bytes.fromhex("95d89b41")

NATIVE_NAME = "Native"
NATIVE_SYMBOL = "ETH"


class SupportsEthCall(Protocol):
    async def eth_call(self, to: str, data: bytes, block: str = "latest") -> bytes: ...


def decode_abi_string(data: bytes) -> str | None:
    """Decode eth_call return data as an ABI string, with bytes32 fallback."""
    if not data:
        return None
    if len(data) >= 64:
        offset = int.from_bytes(data[:32], "big")
        if 0 < offset <= len(data) - 32 and offset % 32 == 0:
            length = int.from_bytes(data[offset : offset + 32], "big")
            start = offset + 32
            if 0 <= length <= len(data) - start:
                text = _as_text(data[start : start + length])
                if text is not None:
                    return text
    if len(data) >= 32:
        text = _as_text(data[:32].rstrip(b"\x00"))
        if text is not None:
            return text
    return _as_text(data.rstrip(b"\x00"))


def _as_text(raw: bytes) -> str | None:
    if not raw:
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None
    text = text.replace("\x00", "").strip()
    if not text:
        return None
    if not all(ch == "\t" or ch == "\n" or ch.isprintable() for ch in text):
        return None
    return text


async def _call_string(client: SupportsEthCall, address: str, selector: bytes) -> str:
    try:
        return decode_abi_string(await client.eth_call(address, selector)) or ""
    except RpcError:
        return ""


async def fetch_token_meta(client: SupportsEthCall, address: str) -> tuple[str, str, int]:
    """Return `(name, symbol, ok)`. Zero address is Native/ETH with no RPC."""
    if address.lower() == ZERO_ADDRESS:
        return NATIVE_NAME, NATIVE_SYMBOL, 1
    name, symbol = await asyncio.gather(
        _call_string(client, address, NAME_SELECTOR),
        _call_string(client, address, SYMBOL_SELECTOR),
    )
    return name, symbol, 1 if (name or symbol) else 0
