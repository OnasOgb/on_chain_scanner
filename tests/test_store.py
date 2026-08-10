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
    assert store.label_for_address("0xabc") == "LAUNCHPAD"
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
