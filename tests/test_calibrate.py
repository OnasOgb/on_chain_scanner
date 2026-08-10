import pytest

from scanner.calibrate import build_report, report_passes
from scanner.classifier.score import Label, classify
from scanner.classifier.skeleton import identity
from scanner.config import Config
from scanner.store import Store

CURVE_HOOK = "0x75a54357d9c78a2db19004a5fdc76c50f9242aec"
FEE_HOOK = "0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544"


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    return Config.load(db_path=tmp_path / "s.db")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "cal.db")
    s.create_schema()
    yield s
    s.close()


def seed(store, config, hook_code, address, fixture, pool_count):
    code = hook_code[fixture]
    store.record_contract(address, identity(code), 1)
    store.record_verdict(classify(code, address, observed_as_hook=True, config=config))
    for i in range(pool_count):
        store.record_pool(f"0x{i:064x}{address[-4:]}", address, "0x0", "0x1", 1 + i)
    store.commit()


def test_report_lists_top_hooks_by_pool_count(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 5)
    seed(store, config, hook_code, FEE_HOOK, "fee_hook", 3)
    report = build_report(store, config, limit=10)
    assert [h for h, _ in report.top_hooks] == [CURVE_HOOK.lower(), FEE_HOOK.lower()]


def test_gate_passes_when_all_top_hooks_are_recovered(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 5)
    report = build_report(store, config, limit=10)
    assert report.missed == []
    assert report_passes(report)


def test_gate_fails_when_a_top_hook_is_not_classified(store, config, hook_code):
    # A hook with pools but no verdict recorded — exactly the failure the gate exists to catch.
    for i in range(4):
        store.record_pool(f"0x{i:064x}dead", "0xdeadbeef", "0x0", "0x1", i)
    store.commit()
    report = build_report(store, config, limit=10)
    assert "0xdeadbeef" in report.missed
    assert not report_passes(report)


def test_gate_fails_on_an_empty_corpus(store, config):
    """No pools means backfill did not run. Never report success."""
    report = build_report(store, config, limit=10)
    assert not report_passes(report)


def test_report_counts_identities_and_contracts(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 2)
    seed(store, config, hook_code, FEE_HOOK, "fee_hook", 1)
    report = build_report(store, config, limit=10)
    assert report.contract_count == 2
    assert report.identity_count == 2


def test_report_summarizes_labels(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 2)
    report = build_report(store, config, limit=10)
    assert report.label_counts.get(str(Label.LAUNCHPAD), 0) >= 1


def test_report_counts_pools(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 4)
    assert build_report(store, config, limit=10).pool_count == 4
