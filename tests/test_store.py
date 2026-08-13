import pytest

from scanner.classifier.score import Label
from scanner.classifier.skeleton import Identity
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
    assert store.list_tables() == ["contracts", "identities", "pools", "cursors"]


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
