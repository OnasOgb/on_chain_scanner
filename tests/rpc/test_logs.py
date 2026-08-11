import pytest

from scanner.rpc.client import RpcError
from scanner.rpc.logs import is_range_error, iter_logs


class FakeClient:
    """Serves logs from a dict of block -> count, enforcing a result cap the
    way the public RPC does."""

    def __init__(self, per_block: dict[int, int], cap: int = 10_000):
        self.per_block = per_block
        self.cap = cap
        self.calls: list[tuple[int, int]] = []

    async def call(self, method, params):
        flt = params[0]
        lo = int(flt["fromBlock"], 16)
        hi = int(flt["toBlock"], 16)
        self.calls.append((lo, hi))
        total = sum(n for b, n in self.per_block.items() if lo <= b <= hi)
        if total > self.cap:
            raise RpcError(-32000, f"logs matched by query exceeds limit of {self.cap}")
        return [
            {"blockNumber": hex(b), "logIndex": hex(i)}
            for b, n in sorted(self.per_block.items())
            if lo <= b <= hi
            for i in range(n)
        ]


def test_is_range_error_detects_public_rpc_result_cap():
    assert is_range_error(RpcError(-32000, "logs matched by query exceeds limit of 10000"))


def test_is_range_error_detects_quicknode_block_range_cap():
    assert is_range_error(RpcError(-32615, "eth_getLogs is limited to a 5 range, upgrade"))


def test_is_range_error_ignores_unrelated_errors():
    assert not is_range_error(RpcError(-32000, "header not found"))


async def test_yields_all_logs_when_under_the_cap():
    client = FakeClient({10: 3, 20: 2})
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=100)]
    assert sum(len(logs) for _, _, logs in chunks) == 5


async def test_splits_range_when_cap_is_exceeded():
    # 12,000 logs in one block range forces a split.
    client = FakeClient({10: 6_000, 90: 6_000}, cap=10_000)
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=100)]
    assert sum(len(logs) for _, _, logs in chunks) == 12_000
    assert len(client.calls) > 1


async def test_chunks_are_yielded_in_ascending_block_order():
    client = FakeClient({b: 400 for b in range(0, 100, 5)}, cap=1_000)
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=99, initial_span=100)]
    starts = [lo for lo, _, _ in chunks]
    assert starts == sorted(starts)


async def test_covers_every_block_exactly_once():
    client = FakeClient({b: 300 for b in range(0, 50)}, cap=1_000)
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=49, initial_span=50)]
    covered = []
    for lo, hi, _ in chunks:
        covered.extend(range(lo, hi + 1))
    assert covered == list(range(0, 50))


async def test_single_block_over_cap_raises_rather_than_looping_forever():
    client = FakeClient({7: 20_000}, cap=10_000)
    with pytest.raises(RpcError):
        [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                    from_block=7, to_block=7)]


async def test_empty_range_yields_nothing():
    client = FakeClient({})
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=10, to_block=5)]
    assert chunks == []


async def test_initial_span_zero_raises_valueerror():
    client = FakeClient({})
    with pytest.raises(ValueError, match="initial_span must be >= 1"):
        [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                    from_block=0, to_block=100, initial_span=0)]


async def test_non_range_error_propagates():
    """Non-range RpcError (e.g. 'header not found') should escape iter_logs unchanged."""
    class FailingClient:
        async def call(self, method, params):
            raise RpcError(-32000, "header not found")

    with pytest.raises(RpcError) as exc_info:
        [c async for c in iter_logs(FailingClient(), address="0xpm", topics=["0xt"],
                                    from_block=0, to_block=100)]
    assert exc_info.value.message == "header not found"


class FakeClientWithBlockRangeCap:
    """Serves logs from a dict of block -> count, enforcing a block range cap
    the way QuickNode Discover tier does."""

    def __init__(self, per_block: dict[int, int], max_range: int = 5):
        self.per_block = per_block
        self.max_range = max_range
        self.calls: list[tuple[int, int]] = []

    async def call(self, method, params):
        flt = params[0]
        lo = int(flt["fromBlock"], 16)
        hi = int(flt["toBlock"], 16)
        self.calls.append((lo, hi))
        range_width = hi - lo + 1
        if range_width > self.max_range:
            raise RpcError(-32615, f"eth_getLogs is limited to a {self.max_range} range, upgrade from discover plan")
        return [
            {"blockNumber": hex(b), "logIndex": hex(i)}
            for b, n in sorted(self.per_block.items())
            if lo <= b <= hi
            for i in range(n)
        ]


async def test_handles_block_range_cap_like_quicknode():
    """Verify iter_logs tiles correctly under QuickNode's block-range cap."""
    # 30 blocks with 100 logs each, but max range is 5.
    # Should split into 6 chunks: [0-4], [5-9], [10-14], [15-19], [20-24], [25-29]
    client = FakeClientWithBlockRangeCap({b: 100 for b in range(0, 30)}, max_range=5)
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=29, initial_span=10)]
    total_logs = sum(len(logs) for _, _, logs in chunks)
    assert total_logs == 3_000
    # Verify no gaps or overlaps
    covered = []
    for lo, hi, _ in chunks:
        covered.extend(range(lo, hi + 1))
    assert covered == list(range(0, 30))
