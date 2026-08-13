import pytest

from scanner.classifier.score import Label
from scanner.classifier.skeleton import Identity
from scanner.config import POOL_MANAGER
from scanner.store import Store

IDENT = Identity(length=10289, digest="66ec05e1cc0db80a5ee0")
OTHER = Identity(length=6660, digest="5093b1e0e624e05956e4")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    s.create_schema()
    yield s
    s.close()


def test_create_schema_is_idempotent(tmp_path):
    s = Store(tmp_path / "t.db")
    s.create_schema()
    s.create_schema()
    s.close()


def test_cursor_defaults_to_zero(store):
    assert store.get_cursor("backfill") == 0


def test_cursor_round_trips(store):
    store.set_cursor("backfill", 12345)
    assert store.get_cursor("backfill") == 12345


def test_cursor_overwrites_rather_than_duplicating(store):
    store.set_cursor("backfill", 1)
    store.set_cursor("backfill", 2)
    assert store.get_cursor("backfill") == 2


def test_record_and_detect_known_contract(store):
    assert not store.known_contract("0xabc")
    store.record_contract("0xabc", IDENT, 100)
    assert store.known_contract("0xabc")


def test_recording_the_same_contract_twice_is_safe(store):
    store.record_contract("0xabc", IDENT, 100)
    store.record_contract("0xabc", IDENT, 200)
    assert store.known_contract("0xabc")


def test_two_addresses_can_share_one_identity(store):
    """The core behaviour: per-token hooks are many addresses, one launchpad."""
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", IDENT, 101)
    stats = store.identity_stats()
    assert stats["contracts"] == 2
    assert stats["identities"] == 1


def test_legacy_pools_schema_gains_factory_and_deployer(tmp_path):
    import sqlite3

    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE pools (
            pool_id TEXT PRIMARY KEY,
            hook TEXT NOT NULL,
            currency0 TEXT NOT NULL,
            currency1 TEXT NOT NULL,
            block_number INTEGER NOT NULL
        );
        """
    )
    conn.execute("INSERT INTO pools VALUES ('0xpool', '0xhook', '0xc0', '0xc1', 9)")
    conn.commit()
    conn.close()

    store = Store(path)
    store.create_schema()
    columns = [name for name, _ in store.table_columns("pools")]
    assert "factory" in columns
    assert "deployer" in columns
    assert "tx_hash" in columns
    _, rows = store.table_rows("pools", limit=10, offset=0)
    row = dict(zip(columns, rows[0]))
    assert row["factory"] == POOL_MANAGER
    assert row["deployer"] == ""
    assert row["tx_hash"] == ""
    token_cols = [name for name, _ in store.table_columns("tokens")]
    assert token_cols == ["address", "name", "symbol", "ok"]
    index_names = [row[1] for row in store._conn.execute("PRAGMA index_list(pools)").fetchall()]
    assert any("block" in name for name in index_names)
    store.set_meta("genesis_unix", "1")
    assert store.get_meta("genesis_unix") == "1"
    store.close()


def test_pools_include_factory_and_empty_deployer(store):
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    columns, rows = store.table_rows("pools", limit=10, offset=0)
    assert "factory" in columns
    assert "deployer" in columns
    assert "tx_hash" in columns
    row = dict(zip(columns, rows[0]))
    assert row["factory"] == POOL_MANAGER
    assert row["deployer"] == ""
    assert row["tx_hash"] == ""


def test_record_pools_batch_and_ids_with_deployer(store):
    store.record_pools([
        ("0xpool1", "0xhook", "0xc0", "0xc1", 10, None, "0x" + "aa" * 20, "0x" + "bb" * 32),
        ("0xpool2", "0xhook", "0xc0", "0xc2", 11, None, "", ""),
    ])
    store.commit()
    assert store.pool_ids_with_deployer() == {"0xpool1"}
    columns, rows = store.table_rows("pools", limit=10, offset=0, sort="block_number", direction="asc")
    by_id = {dict(zip(columns, row))["pool_id"]: dict(zip(columns, row)) for row in rows}
    assert by_id["0xpool1"]["deployer"] == "0x" + "aa" * 20
    assert by_id["0xpool2"]["deployer"] == ""


def test_record_pool_upserts_nonempty_tx_hash_and_deployer(store):
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    store.record_pool(
        "0xpool1", "0xhook", "0xc0", "0xc1", 10,
        deployer="0x" + "aa" * 20, tx_hash="0x" + "bb" * 32,
    )
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10, deployer="", tx_hash="")
    columns, rows = store.table_rows("pools", limit=1, offset=0)
    row = dict(zip(columns, rows[0]))
    assert row["deployer"] == "0x" + "aa" * 20
    assert row["tx_hash"] == "0x" + "bb" * 32


def test_token_helpers_and_unknown_currencies(store):
    zero = "0x" + "00" * 20
    token = "0x" + "11" * 20
    store.record_pool("0xpool1", "0xhook", zero, token, 10)
    assert store.unknown_currencies() == [token]
    store.upsert_token(token, "USD Coin", "USDC", 1)
    assert store.known_token(token)
    assert store.unknown_currencies() == []


def test_created_at_iso_from_meta(store):
    assert store.created_at_iso(10) == ""
    store.set_meta("genesis_unix", "1700000000")
    store.set_meta("block_ms", "100")
    assert store.created_at_iso(10) == "2023-11-14T22:13:21Z"


def test_pool_dashboard_rows_join_tokens_and_search(store):
    zero = "0x" + "00" * 20
    token = "0x" + "11" * 20
    store.set_meta("genesis_unix", "1700000000")
    store.set_meta("block_ms", "100")
    store.record_pool(
        "0x" + "aa" * 32, "0xhook", zero, token, 10,
        deployer="0x" + "dd" * 20, tx_hash="0x" + "ee" * 32,
    )
    store.upsert_token(zero, "Native", "ETH", 1)
    store.upsert_token(token, "USD Coin", "USDC", 1)
    columns, rows = store.pool_dashboard_rows(limit=10, offset=0, filters={"q": "usdc"})
    assert store.pool_dashboard_count(filters={"q": "usdc"}) == 1
    row = dict(zip(columns, rows[0]))
    assert row["token0_symbol"] == "ETH"
    assert row["token0_name"] == "Native"
    assert row["token1_symbol"] == "USDC"
    assert row["token1_name"] == "USD Coin"
    assert row["created_at"] == "2023-11-14T22:13:21Z"
    assert row["deployer"] == "0x" + "dd" * 20


def test_pools_are_recorded_and_counted_per_hook(store):
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    store.record_pool("0xpool2", "0xhook", "0xc0", "0xc2", 11)
    store.record_pool("0xpool3", "0xother", "0xc0", "0xc3", 12)
    assert store.top_hooks_by_pool_count(limit=2) == [("0xhook", 2), ("0xother", 1)]


def test_recording_the_same_pool_twice_does_not_double_count(store):
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    assert store.top_hooks_by_pool_count(limit=1) == [("0xhook", 1)]


def test_identity_groups_returns_groups_with_more_than_one_member(store):
    """The collision-group report the design spec calls for: addresses that
    share an identity, grouped together, so an implausibly large group (or
    one with a tiny skeleton length) is visible for manual inspection."""
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", IDENT, 101)
    store.record_contract("0xccc", OTHER, 102)  # solo, below min_size
    groups = store.identity_groups()
    assert groups == [(IDENT, ["0xaaa", "0xbbb"])]


def test_identity_groups_orders_by_size_descending(store):
    big = Identity(length=100, digest="a" * 20)
    small = Identity(length=200, digest="b" * 20)
    for addr in ["0x1", "0x2", "0x3"]:
        store.record_contract(addr, big, 1)
    for addr in ["0x4", "0x5"]:
        store.record_contract(addr, small, 1)
    groups = store.identity_groups()
    assert [ident for ident, _ in groups] == [big, small]
    assert [len(addrs) for _, addrs in groups] == [3, 2]


def test_identity_groups_respects_min_size(store):
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", IDENT, 101)
    store.record_contract("0xccc", IDENT, 102)
    assert store.identity_groups(min_size=3) == [(IDENT, ["0xaaa", "0xbbb", "0xccc"])]
    assert store.identity_groups(min_size=4) == []


def test_identity_groups_empty_when_no_collisions(store):
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", OTHER, 101)
    assert store.identity_groups() == []


def test_verdict_round_trips(store):
    from scanner.classifier.score import Signals, Verdict
    from scanner.classifier.hookflags import HookFlag

    signals = Signals(
        identity=IDENT, permissions=HookFlag(0x2AEC), bonding_curve=True,
        hook_callbacks_present=10, permissions_consistent=True,
        references_pool_manager=True, launchpad_selector_hits=frozenset(),
        observed_as_hook=True,
    )
    store.record_verdict(Verdict(IDENT, Label.LAUNCHPAD, 110, signals, ("bonding_curve",)))
    assert store.verdict_for(IDENT) == (Label.LAUNCHPAD, 110)


def test_verdict_for_unknown_identity_is_none(store):
    assert store.verdict_for(OTHER) is None


def test_label_for_address_joins_contract_to_identity(store):
    from scanner.classifier.hookflags import HookFlag
    from scanner.classifier.score import Signals, Verdict

    signals = Signals(
        identity=IDENT, permissions=HookFlag(0x2AEC), bonding_curve=True,
        hook_callbacks_present=10, permissions_consistent=True,
        references_pool_manager=True, launchpad_selector_hits=frozenset(),
        observed_as_hook=True,
    )
    store.record_contract("0xABC", IDENT, 100)
    store.record_verdict(Verdict(IDENT, Label.LAUNCHPAD, 110, signals, ()))
    assert store.label_for_address("0xabc") == Label.LAUNCHPAD
    assert store.label_for_address("0xnothere") is None


def test_label_counts_groups_identities(store):
    from scanner.classifier.hookflags import HookFlag
    from scanner.classifier.score import Signals, Verdict

    def verdict(ident, label):
        signals = Signals(
            identity=ident, permissions=HookFlag(0), bonding_curve=False,
            hook_callbacks_present=0, permissions_consistent=True,
            references_pool_manager=False, launchpad_selector_hits=frozenset(),
            observed_as_hook=False,
        )
        return Verdict(ident, label, 0, signals, ())

    store.record_verdict(verdict(IDENT, Label.LAUNCHPAD))
    store.record_verdict(verdict(OTHER, Label.IGNORE))
    assert store.label_counts() == {"LAUNCHPAD": 1, "IGNORE": 1}


def test_record_verdict_upserts_permissions_and_bonding_curve(store):
    """Verify that calling record_verdict twice with different permissions/bonding_curve
    actually updates those columns, not just label/score/reasons.

    This is critical because multiple contract addresses can share one Identity but carry
    different permissions derived from their deployed address.
    """
    from scanner.classifier.hookflags import HookFlag
    from scanner.classifier.score import Signals, Verdict

    # First verdict: permissions=0x1111, bonding_curve=False
    signals1 = Signals(
        identity=IDENT, permissions=HookFlag(0x1111), bonding_curve=False,
        hook_callbacks_present=5, permissions_consistent=True,
        references_pool_manager=True, launchpad_selector_hits=frozenset(),
        observed_as_hook=True,
    )
    verdict1 = Verdict(IDENT, Label.CANDIDATE, 50, signals1, ("signal1",))
    store.record_verdict(verdict1)
    store.commit()

    # Second verdict: same identity, different permissions=0x2222, bonding_curve=True, different label/score
    signals2 = Signals(
        identity=IDENT, permissions=HookFlag(0x2222), bonding_curve=True,
        hook_callbacks_present=10, permissions_consistent=True,
        references_pool_manager=False, launchpad_selector_hits=frozenset(),
        observed_as_hook=False,
    )
    verdict2 = Verdict(IDENT, Label.LAUNCHPAD, 100, signals2, ("signal2",))
    store.record_verdict(verdict2)
    store.commit()

    # Verify label and score updated
    assert store.verdict_for(IDENT) == (Label.LAUNCHPAD, 100)

    # Verify permissions and bonding_curve actually updated in the database
    # by querying directly
    row = store._conn.execute(
        "SELECT label, score, permissions, bonding_curve, reasons FROM identities "
        "WHERE length = ? AND digest = ?",
        (IDENT.length, IDENT.digest),
    ).fetchone()
    assert row is not None
    label_str, score, permissions, bonding_curve, reasons = row
    assert label_str == "LAUNCHPAD"
    assert score == 100
    assert permissions == int(HookFlag(0x2222))  # Should be 0x2222, not 0x1111
    assert bonding_curve == 1  # Should be True (1), not False (0)
    assert reasons == "signal2"  # Should be from second verdict, not first


# --- introspection (dashboard) ---


def test_list_tables_returns_all_known_tables(store):
    assert store.list_tables() == ["contracts", "identities", "pools", "tokens", "cursors"]


def test_table_columns_returns_name_and_type_pairs(store):
    columns = store.table_columns("contracts")
    names = [name for name, _ in columns]
    assert names == ["address", "length", "digest", "first_seen_block"]


def test_table_columns_rejects_unknown_table(store):
    with pytest.raises(ValueError):
        store.table_columns("secrets")


def test_table_row_count_reflects_inserts(store):
    assert store.table_row_count("contracts") == 0
    store.record_contract("0xaaa", IDENT, 100)
    assert store.table_row_count("contracts") == 1


def test_table_row_count_rejects_unknown_table(store):
    with pytest.raises(ValueError):
        store.table_row_count("secrets")


def test_table_rows_returns_columns_and_data(store):
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", OTHER, 101)
    columns, rows = store.table_rows("contracts", limit=10, offset=0)
    assert columns == ["address", "length", "digest", "first_seen_block"]
    assert len(rows) == 2


def test_table_rows_respects_limit_and_offset(store):
    for i in range(5):
        store.record_contract(f"0x{i:040x}", IDENT, i)
    _, page1 = store.table_rows("contracts", limit=2, offset=0)
    _, page2 = store.table_rows("contracts", limit=2, offset=2)
    assert len(page1) == 2
    assert len(page2) == 2
    assert page1 != page2


def test_table_rows_rejects_unknown_table(store):
    with pytest.raises(ValueError):
        store.table_rows("secrets", limit=10, offset=0)


def test_table_rows_filters_contracts_by_created_block(store):
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", OTHER, 200)
    store.record_contract("0xccc", IDENT, 300)
    columns, rows = store.table_rows(
        "contracts", limit=10, offset=0, filters={"from_block": 200, "to_block": 250},
    )
    assert columns == ["address", "length", "digest", "first_seen_block"]
    assert [row[0] for row in rows] == ["0xbbb"]
    assert store.table_row_count("contracts", filters={"from_block": 200, "to_block": 250}) == 1


def test_table_rows_filters_contracts_by_search(store):
    store.record_contract("0xabc111", IDENT, 10)
    store.record_contract("0xdef222", OTHER, 11)
    _, rows = store.table_rows("contracts", limit=10, offset=0, filters={"q": "ABC"})
    assert [row[0] for row in rows] == ["0xabc111"]


def test_table_rows_filters_identities_by_label_and_score(store):
    store._conn.execute(
        "INSERT INTO identities (length, digest, label, score, permissions, bonding_curve, reasons) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (100, "aaa", "LAUNCHPAD", 90, 0, 1, "bonding_curve"),
    )
    store._conn.execute(
        "INSERT INTO identities (length, digest, label, score, permissions, bonding_curve, reasons) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (200, "bbb", "IGNORE", 10, 0, 0, ""),
    )
    store.commit()
    _, rows = store.table_rows(
        "identities", limit=10, offset=0, filters={"label": "LAUNCHPAD", "min_score": 60},
    )
    assert len(rows) == 1
    assert rows[0][2] == "LAUNCHPAD"
    _, none = store.table_rows(
        "identities", limit=10, offset=0, filters={"label": "LAUNCHPAD", "bonding_curve": 0},
    )
    assert none == []


def test_table_rows_orders_contracts_newest_first(store):
    store.record_contract("0xold", IDENT, 10)
    store.record_contract("0xnew", OTHER, 99)
    _, rows = store.table_rows("contracts", limit=10, offset=0)
    assert [row[0] for row in rows] == ["0xnew", "0xold"]


def test_table_rows_sorts_by_requested_column(store):
    store.record_contract("0xbbb", IDENT, 10)
    store.record_contract("0xaaa", OTHER, 99)
    _, asc = store.table_rows("contracts", limit=10, offset=0, sort="address", direction="asc")
    _, desc = store.table_rows("contracts", limit=10, offset=0, sort="address", direction="desc")
    assert [row[0] for row in asc] == ["0xaaa", "0xbbb"]
    assert [row[0] for row in desc] == ["0xbbb", "0xaaa"]


def test_table_rows_rejects_unknown_sort_column(store):
    with pytest.raises(ValueError, match="unknown sort column"):
        store.table_rows("contracts", limit=10, offset=0, sort="drop_table")


def test_postgres_reconnects_after_stale_ssl(monkeypatch):
    from scanner import store as store_mod

    if store_mod.psycopg2 is None:
        pytest.skip("psycopg2 not installed")

    class FakeCursor:
        def __init__(self, conn):
            self._conn = conn

        def execute(self, *a, **k):
            self._conn.calls += 1
            if self._conn.fail:
                raise store_mod.psycopg2.OperationalError(
                    "SSL connection has been closed unexpectedly"
                )

        def fetchall(self):
            return [
                ("address", "text"),
                ("length", "integer"),
                ("digest", "text"),
                ("first_seen_block", "integer"),
            ]

        def close(self):
            return None

    class FakeConn:
        def __init__(self, fail: bool):
            self.fail = fail
            self.calls = 0

        def cursor(self):
            return FakeCursor(self)

        def close(self):
            return None

        def commit(self):
            return None

    created = []

    def fake_connect(url, **kw):
        created.append(kw)
        return FakeConn(fail=len(created) == 1)

    monkeypatch.setattr(store_mod.psycopg2, "connect", fake_connect)
    s = Store("postgresql://u:p@localhost/db")
    cols = s.table_columns("contracts")
    assert [name for name, _ in cols] == ["address", "length", "digest", "first_seen_block"]
    assert len(created) == 2
    assert created[0].get("keepalives") == 1
    s.close()
