import pytest

from scanner.classifier.score import Label
from scanner.classifier.skeleton import identity
from scanner.config import Config
from scanner.sources.backfill import InitializeEvent, parse_initialize, run_backfill
from scanner.store import Store

ZERO = "0x" + "00" * 20
CURVE_HOOK = "0x75a54357d9c78a2db19004a5fdc76c50f9242aec"


def make_log(
    pool_id, currency0, currency1, hooks, block_number, fee=3000, tick_spacing=60,
    tx_hash=None,
):
    """Build an Initialize log the way PoolManager emits it: three indexed
    topics, then five 32-byte data words."""
    def word(value: int) -> str:
        return f"{value & (2**256 - 1):064x}"

    data = (
        word(fee)
        + word(tick_spacing)
        + word(int(hooks, 16))
        + word(0)  # sqrtPriceX96
        + word(0)  # tick
    )
    log = {
        "topics": [
            "0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438",
            pool_id,
            "0x" + "00" * 12 + currency0.removeprefix("0x"),
            "0x" + "00" * 12 + currency1.removeprefix("0x"),
        ],
        "data": "0x" + data,
        "blockNumber": hex(block_number),
    }
    if tx_hash:
        log["transactionHash"] = tx_hash
    return log


def test_parse_initialize_extracts_all_fields():
    log = make_log("0x" + "ab" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 500)
    event = parse_initialize(log)
    assert event == InitializeEvent(
        pool_id="0x" + "ab" * 32,
        currency0=ZERO,
        currency1="0x" + "11" * 20,
        fee=3000,
        tick_spacing=60,
        hooks=CURVE_HOOK,
        block_number=500,
        tx_hash="",
    )


def test_parse_initialize_keeps_transaction_hash():
    tx = "0x" + "ab" * 32
    log = make_log("0x" + "cd" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 500, tx_hash=tx)
    assert parse_initialize(log).tx_hash == tx


def test_parse_initialize_handles_hookless_pool():
    log = make_log("0x" + "cd" * 32, ZERO, "0x" + "11" * 20, ZERO, 7)
    assert parse_initialize(log).hooks == ZERO


def test_parse_initialize_handles_negative_tick_spacing():
    # int24 is two's complement; -60 must not decode as a huge positive.
    log = make_log("0x" + "ef" * 32, ZERO, "0x" + "11" * 20, ZERO, 9, tick_spacing=-60)
    assert parse_initialize(log).tick_spacing == -60


class FakeLogsClient:
    def __init__(self, logs):
        self._logs = logs

    async def call(self, method, params):
        flt = params[0]
        lo, hi = int(flt["fromBlock"], 16), int(flt["toBlock"], 16)
        return [log for log in self._logs if lo <= int(log["blockNumber"], 16) <= hi]


class FakeCodeClient:
    def __init__(self, code_by_address):
        self._code = {a.lower(): c for a, c in code_by_address.items()}
        self.calls = 0

    async def get_code(self, address):
        self.calls += 1
        return self._code.get(address.lower(), b"")


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    return Config.load(db_path=tmp_path / "s.db")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "backfill.db")
    s.create_schema()
    yield s
    s.close()


async def test_backfill_records_pools_and_classifies_hooks(store, config, hook_code):
    logs = [make_log("0x" + "01" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 10)]
    stats = await run_backfill(
        logs_client=FakeLogsClient(logs),
        code_client=FakeCodeClient({CURVE_HOOK: hook_code["curve_hook"]}),
        store=store, config=config, head=100,
    )
    assert stats["pools"] == 1
    assert stats["contracts"] == 1
    assert store.top_hooks_by_pool_count(limit=1) == [(CURVE_HOOK.lower(), 1)]
    label, _ = store.verdict_for(identity(hook_code["curve_hook"]))
    assert label is Label.LAUNCHPAD


async def test_backfill_skips_the_zero_hook(store, config):
    logs = [make_log("0x" + "02" * 32, ZERO, "0x" + "11" * 20, ZERO, 10)]
    code_client = FakeCodeClient({})
    stats = await run_backfill(
        logs_client=FakeLogsClient(logs), code_client=code_client,
        store=store, config=config, head=100,
    )
    assert stats["pools"] == 1
    assert code_client.calls == 0  # never fetch code for a hookless pool


async def test_backfill_fetches_each_address_only_once(store, config, hook_code):
    logs = [
        make_log("0x" + "03" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 10),
        make_log("0x" + "04" * 32, ZERO, "0x" + "22" * 20, CURVE_HOOK, 11),
    ]
    code_client = FakeCodeClient({CURVE_HOOK: hook_code["curve_hook"]})
    await run_backfill(logs_client=FakeLogsClient(logs), code_client=code_client,
                       store=store, config=config, head=100)
    assert code_client.calls == 1


async def test_backfill_advances_the_cursor(store, config):
    await run_backfill(logs_client=FakeLogsClient([]), code_client=FakeCodeClient({}),
                       store=store, config=config, head=250)
    assert store.get_cursor("backfill") == 250


async def test_backfill_resumes_from_the_cursor(store, config, hook_code):
    """Resuming from a stored cursor must both skip everything strictly
    before it AND still pick up everything at-or-after it. A test that only
    checks the "before" half would also pass a broken implementation that
    ignores the cursor and starts from some other unrelated block (e.g.
    `head`) — as long as that block also happens to exclude the earlier log.
    So this asserts on a log behind the cursor (excluded) and a log at/after
    it (included) in the same run.
    """
    store.set_cursor("backfill", 50)
    logs = [
        make_log("0x" + "05" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 10),  # behind cursor
        make_log("0x" + "15" * 32, ZERO, "0x" + "22" * 20, CURVE_HOOK, 50),  # at cursor
    ]
    stats = await run_backfill(
        logs_client=FakeLogsClient(logs),
        code_client=FakeCodeClient({CURVE_HOOK: hook_code["curve_hook"]}),
        store=store, config=config, head=100,
    )
    assert stats["pools"] == 1  # only the block-50 log is at/after the cursor


async def test_backfill_writes_tx_hash_and_deployer(store, config):
    tx = "0x" + "11" * 32
    deployer = "0x" + "aa" * 20
    token = "0x" + "22" * 20
    from scanner.tokens import NAME_SELECTOR, SYMBOL_SELECTOR, decode_abi_string

    def abi_string(text: str) -> bytes:
        raw = text.encode()
        pad = (32 - len(raw) % 32) % 32
        return (32).to_bytes(32, "big") + len(raw).to_bytes(32, "big") + raw + b"\x00" * pad

    class Client(FakeCodeClient):
        def __init__(self):
            super().__init__({})
            self.tx_calls = 0

        async def get_transaction(self, tx_hash):
            self.tx_calls += 1
            assert tx_hash == tx
            return {"from": deployer}

        async def eth_call(self, to, data, block="latest"):
            if data == NAME_SELECTOR:
                return abi_string("USD Coin")
            if data == SYMBOL_SELECTOR:
                return abi_string("USDC")
            return b""

    logs = [make_log("0x" + "01" * 32, ZERO, token, ZERO, 10, tx_hash=tx)]
    client = Client()
    await run_backfill(
        logs_client=FakeLogsClient(logs), code_client=client,
        store=store, config=config, head=100,
    )
    assert client.tx_calls == 1
    columns, rows = store.table_rows("pools", limit=10, offset=0)
    row = dict(zip(columns, rows[0]))
    assert row["tx_hash"] == tx
    assert row["deployer"] == deployer
    assert store.known_token(ZERO)
    assert store.known_token(token.lower())
    assert decode_abi_string(abi_string("USDC")) == "USDC"


async def test_backfill_collapses_two_addresses_onto_one_identity(store, config, hook_code):
    """Per-token hooks: distinct addresses, same launchpad."""
    addr_a = "0x441f773b3bb1ed4c6457d0528624112e43c02acc"
    addr_b = "0x778b0c4eea7d35d66513b587ba87fc9084b0eacc"
    logs = [
        make_log("0x" + "06" * 32, ZERO, "0x" + "11" * 20, addr_a, 10),
        make_log("0x" + "07" * 32, ZERO, "0x" + "22" * 20, addr_b, 11),
    ]
    await run_backfill(
        logs_client=FakeLogsClient(logs),
        code_client=FakeCodeClient({addr_a: hook_code["pair_a"], addr_b: hook_code["pair_b"]}),
        store=store, config=config, head=100,
    )
    stats = store.identity_stats()
    assert stats["contracts"] == 2
    assert stats["identities"] == 1
