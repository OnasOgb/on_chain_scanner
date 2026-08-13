import asyncio

import pytest

from scanner.config import Config
from scanner.rpc.client import RpcError
from scanner.sources.enrich import measure_chain_clock, run_enrich
from scanner.store import ZERO_ADDRESS, Store
from scanner.tokens import NAME_SELECTOR, SYMBOL_SELECTOR

ZERO = ZERO_ADDRESS
TOKEN = "0x" + "11" * 20
DEPLOYER = "0x" + "aa" * 20
TX = "0x" + "cd" * 32
POOL = "0x" + "ab" * 32


def make_log(pool_id, currency0, currency1, hooks, block_number, tx_hash=None):
    def word(value: int) -> str:
        return f"{value & (2**256 - 1):064x}"

    data = word(3000) + word(60) + word(int(hooks, 16)) + word(0) + word(0)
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


class FakeLogsClient:
    def __init__(self, logs):
        self._logs = logs

    async def call(self, method, params):
        flt = params[0]
        lo, hi = int(flt["fromBlock"], 16), int(flt["toBlock"], 16)
        return [log for log in self._logs if lo <= int(log["blockNumber"], 16) <= hi]


def abi_string(text: str) -> bytes:
    raw = text.encode()
    pad = (32 - len(raw) % 32) % 32
    return (32).to_bytes(32, "big") + len(raw).to_bytes(32, "big") + raw + b"\x00" * pad


class FakeQnClient:
    def __init__(self, *, head=100, txs=None, calls=None):
        self._head = head
        self._txs = {k.lower(): v for k, v in (txs or {}).items()}
        self._calls = calls or {}
        self.tx_calls = 0
        self.block_calls = 0

    async def block_number(self):
        return self._head

    async def get_block(self, n, full_txs=False):
        self.block_calls += 1
        return {"timestamp": hex(1_700_000_000 + n)}

    async def get_transaction(self, tx_hash):
        self.tx_calls += 1
        return self._txs[tx_hash.lower()]

    async def eth_call(self, to, data, block="latest"):
        key = (to.lower(), data)
        if key not in self._calls:
            raise RpcError(-32000, "execution reverted")
        return self._calls[key]


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    return Config.load(db_path=tmp_path / "s.db")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "enrich.db")
    s.create_schema()
    yield s
    s.close()


def _token_calls(address=TOKEN):
    return {
        (address.lower(), NAME_SELECTOR): abi_string("USD Coin"),
        (address.lower(), SYMBOL_SELECTOR): abi_string("USDC"),
    }


async def test_enrich_writes_deployer_and_token(store, config):
    store.record_pool(POOL, ZERO, ZERO, TOKEN, 10)
    store.commit()
    assert not store.pool_has_deployer(POOL)

    logs = [make_log(POOL, ZERO, TOKEN, ZERO, 10, tx_hash=TX)]
    qn = FakeQnClient(head=100, txs={TX: {"from": DEPLOYER}}, calls=_token_calls())
    stats = await run_enrich(
        logs_client=FakeLogsClient(logs), qn_client=qn, store=store, config=config,
    )
    assert stats["deployers"] == 1
    assert store.pool_has_deployer(POOL)
    assert store.pool_tx_hash(POOL) == TX
    columns, rows = store.table_rows("pools", limit=10, offset=0)
    row = dict(zip(columns, rows[0]))
    assert row["deployer"] == DEPLOYER
    assert store.known_token(ZERO)
    assert store.known_token(TOKEN)
    assert store.get_meta("genesis_unix") is not None
    assert store.get_meta("block_ms") is not None


async def test_enrich_resumes_from_deployer_cursor(store, config):
    store.set_cursor("enrich_deployer", 50)
    old_tx = "0x" + "11" * 32
    new_tx = "0x" + "22" * 32
    old_pool = "0x" + "05" * 32
    new_pool = "0x" + "15" * 32
    logs = [
        make_log(old_pool, ZERO, TOKEN, ZERO, 10, tx_hash=old_tx),
        make_log(new_pool, ZERO, "0x" + "33" * 20, ZERO, 60, tx_hash=new_tx),
    ]
    qn = FakeQnClient(
        head=100,
        txs={old_tx: {"from": DEPLOYER}, new_tx: {"from": "0x" + "bb" * 20}},
        calls=_token_calls("0x" + "33" * 20) | _token_calls(),
    )
    stats = await run_enrich(
        logs_client=FakeLogsClient(logs), qn_client=qn, store=store, config=config,
    )
    assert qn.tx_calls == 1
    assert stats["deployers"] == 1
    assert store.get_cursor("enrich_deployer") == 100
    assert not store.pool_has_deployer(old_pool)
    assert store.pool_has_deployer(new_pool)


async def test_enrich_emits_progress_before_get_transaction(store, config):
    """First progress tick must happen before any QN tx fetch, or the CLI
    looks hung during the opening getLogs / getTransaction batch."""
    seen = []

    class Qn(FakeQnClient):
        async def get_transaction(self, tx_hash):
            assert seen, "progress should fire before the first getTransaction"
            return await super().get_transaction(tx_hash)

    logs = [make_log(POOL, ZERO, TOKEN, ZERO, 10, tx_hash=TX)]
    qn = Qn(head=100, txs={TX: {"from": DEPLOYER}}, calls=_token_calls())

    def progress(block, deployers, tokens, total=None, phase="deployers"):
        seen.append((phase, block, deployers, tokens, total))

    await run_enrich(
        logs_client=FakeLogsClient(logs), qn_client=qn, store=store, config=config,
        progress=progress,
    )
    assert seen[0][0] == "deployers"
    assert seen[0][1] == 0  # cursor starts at 0
    assert any(phase == "tokens" for phase, *_ in seen)


async def test_enrich_fetches_transactions_concurrently(store, config):
    inflight = {"now": 0, "max": 0}
    logs = [
        make_log("0x" + f"{i:064x}", ZERO, TOKEN, ZERO, 10 + i, tx_hash="0x" + f"{i+1:064x}")
        for i in range(5)
    ]

    class Qn(FakeQnClient):
        async def get_transaction(self, tx_hash):
            inflight["now"] += 1
            inflight["max"] = max(inflight["max"], inflight["now"])
            await asyncio.sleep(0.05)
            inflight["now"] -= 1
            self.tx_calls += 1
            return {"from": DEPLOYER}

    qn = Qn(head=100, calls=_token_calls())
    qn.tx_calls = 0
    await run_enrich(
        logs_client=FakeLogsClient(logs), qn_client=qn, store=store, config=config,
    )
    assert qn.tx_calls == 5
    assert inflight["max"] > 1


async def test_enrich_skips_get_transaction_when_deployer_present(store, config):
    store.record_pool(POOL, ZERO, ZERO, TOKEN, 10, deployer=DEPLOYER, tx_hash=TX)
    store.commit()
    logs = [make_log(POOL, ZERO, TOKEN, ZERO, 10, tx_hash="0x" + "ff" * 32)]
    qn = FakeQnClient(head=100, txs={}, calls=_token_calls())
    await run_enrich(
        logs_client=FakeLogsClient(logs), qn_client=qn, store=store, config=config,
    )
    assert qn.tx_calls == 0
    assert store.pool_tx_hash(POOL) == TX
    columns, rows = store.table_rows("pools", limit=1, offset=0)
    assert dict(zip(columns, rows[0]))["deployer"] == DEPLOYER


async def test_chain_clock_is_not_remeasured(store):
    store.set_meta("genesis_unix", "1.5")
    store.set_meta("block_ms", "100.0")

    class Boom:
        async def block_number(self):
            raise AssertionError("clock already persisted")

        async def get_block(self, *a, **k):
            raise AssertionError("clock already persisted")

    genesis, block_ms = await measure_chain_clock(Boom(), store)
    assert genesis == 1.5
    assert block_ms == 100.0
