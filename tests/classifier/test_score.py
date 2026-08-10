import pytest

from scanner.classifier.hookflags import HookFlag
from scanner.classifier.score import Label, classify, extract_signals
from scanner.config import Config

POOL_MANAGER = "0x8366a39cc670b4001a1121b8f6a443a643e40951"
CURVE_HOOK = "0x75a54357d9c78a2db19004a5fdc76c50f9242aec"
FEE_HOOK = "0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544"


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    return Config.load(db_path=tmp_path / "s.db")


def test_extracts_signals_from_a_real_bonding_curve_hook(hook_code):
    signals = extract_signals(
        hook_code["curve_hook"],
        CURVE_HOOK,
        observed_as_hook=True,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=frozenset(),
    )
    assert signals.bonding_curve is True
    assert signals.references_pool_manager is True
    assert signals.observed_as_hook is True
    assert signals.hook_callbacks_present == 10
    assert signals.permissions == HookFlag(0x2AEC)


def test_permissions_consistent_when_all_claimed_callbacks_exist(hook_code):
    # Real hooks implement all ten, so every claimed permission is backed.
    signals = extract_signals(
        hook_code["fee_hook"],
        FEE_HOOK,
        observed_as_hook=True,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=frozenset(),
    )
    assert signals.permissions_consistent is True


def test_permissions_inconsistent_when_callbacks_are_missing():
    # Address claims BEFORE_SWAP but the code implements nothing.
    signals = extract_signals(
        bytes([0x60, 0x80]),
        "0x" + "00" * 19 + "80",
        observed_as_hook=False,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=frozenset(),
    )
    assert signals.permissions_consistent is False


def test_real_bonding_curve_hook_classifies_as_launchpad(hook_code, config):
    verdict = classify(hook_code["curve_hook"], CURVE_HOOK, observed_as_hook=True, config=config)
    assert verdict.label is Label.LAUNCHPAD
    assert "bonding_curve" in verdict.reasons


def test_largest_fee_hook_classifies_at_least_as_candidate(hook_code, config):
    # 233 pools on mainnet. Not a bonding curve, so it should still clear
    # CANDIDATE on the hook + PoolManager + interface signals alone.
    verdict = classify(hook_code["fee_hook"], FEE_HOOK, observed_as_hook=True, config=config)
    assert verdict.label in {Label.LAUNCHPAD, Label.CANDIDATE}


def test_trivial_non_hook_code_is_ignored(config):
    verdict = classify(bytes([0x60, 0x80, 0x60, 0x40]), "0x" + "00" * 20,
                       observed_as_hook=False, config=config)
    assert verdict.label is Label.IGNORE


def test_empty_code_is_ignored(config):
    verdict = classify(b"", "0x" + "00" * 20, observed_as_hook=False, config=config)
    assert verdict.label is Label.IGNORE
    assert verdict.score == 0


def test_score_is_never_negative(config):
    # An inconsistent-permissions penalty must not produce a negative score.
    verdict = classify(bytes([0x60, 0x80]), "0x" + "00" * 19 + "80",
                       observed_as_hook=False, config=config)
    assert verdict.score >= 0


def test_reasons_explain_the_score(hook_code, config):
    verdict = classify(hook_code["curve_hook"], CURVE_HOOK, observed_as_hook=True, config=config)
    assert verdict.reasons
    assert all(isinstance(r, str) for r in verdict.reasons)


def test_launchpad_selector_hits_are_capped(hook_code, config):
    # Feed every selector in the contract as "launchpad verbs"; the cap must
    # stop them from dominating the score. Score the inflated signals directly.
    from scanner.classifier.bytecode import selectors as all_selectors
    from scanner.classifier.score import score_signals

    signals = extract_signals(
        hook_code["fee_hook"],
        FEE_HOOK,
        observed_as_hook=True,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=all_selectors(hook_code["fee_hook"]),
    )
    assert len(signals.launchpad_selector_hits) > 3
    # Score the inflated signals directly to test the cap
    score, reasons = score_signals(signals, config.score_weights)
    uncapped = config.score_weights["launchpad_selector"] * len(signals.launchpad_selector_hits)
    assert uncapped > config.score_weights["launchpad_selector_cap"]
    # The contribution from selector hits must equal the cap, not the uncapped value
    cap = config.score_weights["launchpad_selector_cap"]
    base_score = (
        config.score_weights["observed_as_hook"]
        + config.score_weights["references_pool_manager"]
        + config.score_weights["implements_hook_interface"]
    )
    assert score == base_score + cap


def test_identity_is_carried_on_the_verdict(hook_code, config):
    from scanner.classifier.skeleton import identity

    verdict = classify(hook_code["pair_a"], "0x441f773b3bb1ed4c6457d0528624112e43c02acc",
                       observed_as_hook=True, config=config)
    assert verdict.identity == identity(hook_code["pair_a"])
