import asyncio
import ssl

import httpx
import pytest

from scanner.rpc.client import JsonRpcClient, RpcError


def make_client(handler, **kwargs):
    transport = httpx.MockTransport(handler)
    return JsonRpcClient("https://rpc.example", transport=transport, max_rps=1000.0, **kwargs)


async def test_call_returns_result():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x2a"})

    async with make_client(handler) as client:
        assert await client.call("eth_blockNumber", []) == "0x2a"


async def test_block_number_decodes_hex():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x1ecb71e"})

    async with make_client(handler) as client:
        assert await client.block_number() == 32290590


async def test_get_code_returns_bytes():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x6080"})

    async with make_client(handler) as client:
        assert await client.get_code("0x" + "11" * 20) == bytes([0x60, 0x80])


async def test_get_transaction_returns_dict():
    def handler(request):
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": {"from": "0xabc", "hash": "0x1"}},
        )

    async with make_client(handler) as client:
        assert await client.get_transaction("0x1") == {"from": "0xabc", "hash": "0x1"}


async def test_get_transaction_missing_raises():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": None})

    async with make_client(handler) as client:
        with pytest.raises(RpcError):
            await client.get_transaction("0x1")


async def test_eth_call_returns_bytes():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x6080"})

    async with make_client(handler) as client:
        assert await client.eth_call("0x" + "11" * 20, bytes.fromhex("06fdde03")) == bytes(
            [0x60, 0x80]
        )


async def test_eth_call_empty_result():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x"})

    async with make_client(handler) as client:
        assert await client.eth_call("0x" + "11" * 20, bytes.fromhex("06fdde03")) == b""


async def test_get_block_returns_dict():
    def handler(request):
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1, "result": {"number": "0x1", "timestamp": "0x64"}},
        )

    async with make_client(handler) as client:
        assert await client.get_block(1) == {"number": "0x1", "timestamp": "0x64"}


async def test_get_code_handles_empty_account():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x"})

    async with make_client(handler) as client:
        assert await client.get_code("0x" + "11" * 20) == b""


async def test_json_rpc_error_raises_rpc_error_with_code():
    def handler(request):
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1,
                  "error": {"code": -32615, "message": "eth_getLogs is limited to a 5 range"}},
        )

    async with make_client(handler) as client:
        with pytest.raises(RpcError) as excinfo:
            await client.call("eth_getLogs", [{}])
        assert excinfo.value.code == -32615
        assert "5 range" in excinfo.value.message


async def test_retries_on_429_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    async with make_client(handler, backoff_base=0.0) as client:
        assert await client.call("eth_blockNumber", []) == "ok"
    assert calls["n"] == 3


async def test_retries_on_ssl_error_then_succeeds():
    """ssl.SSLError derives from OSError, not httpx.TransportError, so it
    needs its own clause in the retry predicate. This crashed a real
    backfill run against the public RPC endpoint mid-execution."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 2:
            raise ssl.SSLError("EOF occurred in violation of protocol")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    async with make_client(handler, backoff_base=0.0) as client:
        assert await client.call("eth_blockNumber", []) == "ok"
    assert calls["n"] == 2


async def test_gives_up_after_max_retries():
    def handler(request):
        return httpx.Response(429)

    async with make_client(handler, backoff_base=0.0, max_retries=2) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await client.call("eth_blockNumber", [])


async def test_413_raises_immediately_without_retrying():
    """413 is a provider plan limit, not congestion. Retrying wastes budget."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(413, json={
            "jsonrpc": "2.0", "id": 1,
            "error": {"code": -32615, "message": "eth_getLogs is limited to a 5 range"}})

    async with make_client(handler, backoff_base=0.0) as client:
        with pytest.raises(RpcError):
            await client.call("eth_getLogs", [{}])
    assert calls["n"] == 1


async def test_sends_a_non_default_user_agent():
    """The public endpoint returns 403 for urllib's default agent."""
    seen = {}

    def handler(request):
        seen["ua"] = request.headers.get("user-agent", "")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    async with make_client(handler) as client:
        await client.call("eth_blockNumber", [])
    assert seen["ua"]
    assert "python-httpx" not in seen["ua"].lower()


async def test_rate_limiter_spaces_out_requests():
    import time

    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    transport = httpx.MockTransport(handler)
    async with JsonRpcClient("https://rpc.example", transport=transport, max_rps=20.0) as client:
        start = time.monotonic()
        for _ in range(3):
            await client.call("eth_blockNumber", [])
        elapsed = time.monotonic() - start
    assert elapsed >= 0.10  # two gaps of at least 1/20s


def test_max_retries_zero_raises_value_error():
    """max_retries=0 is invalid; must be at least 1."""
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    with pytest.raises(ValueError, match="max_retries must be at least 1"):
        make_client(handler, max_retries=0)


async def test_rate_limiter_enforces_spacing_under_concurrent_calls():
    """Rate limiter must space requests even when called concurrently via asyncio.gather."""
    import time

    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    transport = httpx.MockTransport(handler)
    async with JsonRpcClient("https://rpc.example", transport=transport, max_rps=10.0) as client:
        start = time.monotonic()
        # Five concurrent calls at 10 rps should take at least 0.4s (4 gaps of 0.1s each)
        await asyncio.gather(
            client.call("eth_blockNumber", []),
            client.call("eth_blockNumber", []),
            client.call("eth_blockNumber", []),
            client.call("eth_blockNumber", []),
            client.call("eth_blockNumber", []),
        )
        elapsed = time.monotonic() - start
    assert elapsed >= 0.40  # four gaps of at least 1/10s
