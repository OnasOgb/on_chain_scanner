"""Async JSON-RPC client with rate limiting and retry.

Both endpoints have quirks that are handled here rather than at call sites:
the public RPC returns 403 for a default User-Agent and 429s above roughly
2-5 req/s; QuickNode returns 413 with code -32615 for plan limits, which is
permanent and must not be retried.
"""

from __future__ import annotations

import asyncio
import ssl
import time
from typing import Any, Self

import httpx

USER_AGENT = "scanner/0.1"
_PERMANENT_STATUS = frozenset({413})
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


class JsonRpcClient:
    def __init__(
        self,
        url: str,
        *,
        max_rps: float = 2.0,
        timeout: float = 60.0,
        max_retries: int = 5,
        backoff_base: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if max_retries < 1:
            raise ValueError(
                f"max_retries must be at least 1, got {max_retries}; "
                "set to 1 for single attempts without retry, or higher to retry"
            )
        self._url = url
        self._min_interval = 1.0 / max_rps if max_rps > 0 else 0.0
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._last_request = 0.0
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
            limits=httpx.Limits(max_connections=50, max_keepalive_connections=50),
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _throttle(self) -> None:
        async with self._lock:
            gap = time.monotonic() - self._last_request
            if gap < self._min_interval:
                await asyncio.sleep(self._min_interval - gap)
            self._last_request = time.monotonic()

    async def call(self, method: str, params: list[Any]) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        last_error: Exception | None = None

        for attempt in range(self._max_retries):
            await self._throttle()
            try:
                response = await self._client.post(self._url, json=payload)
            except (httpx.TimeoutException, httpx.TransportError, ssl.SSLError) as exc:
                last_error = exc
                await asyncio.sleep(self._backoff_base * (attempt + 1))
                continue

            if response.status_code in _PERMANENT_STATUS:
                self._raise_for_body(response)
                response.raise_for_status()
            if response.status_code in _RETRY_STATUS:
                last_error = httpx.HTTPStatusError(
                    f"{response.status_code} from {method}",
                    request=response.request,
                    response=response,
                )
                await asyncio.sleep(self._backoff_base * (attempt + 1))
                continue

            response.raise_for_status()
            body = response.json()
            if "error" in body:
                error = body["error"]
                raise RpcError(error.get("code", 0), error.get("message", ""))
            return body["result"]

        if last_error is None:
            raise RuntimeError(
                f"call() exhausted {self._max_retries} attempts but produced no error; "
                "this should not happen"
            )
        raise last_error

    @staticmethod
    def _raise_for_body(response: httpx.Response) -> None:
        try:
            body = response.json()
        except ValueError:
            return
        if isinstance(body, dict) and "error" in body:
            error = body["error"]
            raise RpcError(error.get("code", 0), error.get("message", ""))

    async def block_number(self) -> int:
        return int(await self.call("eth_blockNumber", []), 16)

    async def get_code(self, address: str) -> bytes:
        result: str = await self.call("eth_getCode", [address, "latest"])
        return bytes.fromhex(result.removeprefix("0x"))

    async def get_transaction(self, tx_hash: str) -> dict[str, Any]:
        result = await self.call("eth_getTransactionByHash", [tx_hash])
        if not result:
            raise RpcError(-32000, f"transaction not found: {tx_hash}")
        return result

    async def eth_call(self, to: str, data: bytes, block: str = "latest") -> bytes:
        result = await self.call(
            "eth_call",
            [{"to": to, "data": "0x" + data.hex()}, block],
        )
        if not result or result == "0x":
            return b""
        return bytes.fromhex(result.removeprefix("0x"))

    async def get_block(self, block_number: int, full_txs: bool = False) -> dict[str, Any]:
        result = await self.call("eth_getBlockByNumber", [hex(block_number), full_txs])
        if not result:
            raise RpcError(-32000, f"block not found: {block_number}")
        return result
