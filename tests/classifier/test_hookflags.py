import pytest

from scanner.classifier.hookflags import (
    ALL_HOOK_MASK,
    CALLBACK_FOR_FLAG,
    HookFlag,
    is_bonding_curve,
    permissions,
)


def test_decodes_measured_fee_hook_flags():
    # 0x4e34...a544 -> 0x2544, observed serving 233 pools on mainnet.
    flags = permissions("0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544")
    assert flags == HookFlag(0x2544)
    assert HookFlag.BEFORE_INITIALIZE in flags
    assert HookFlag.AFTER_SWAP in flags
    assert HookFlag.AFTER_SWAP_RETURNS_DELTA in flags
    assert HookFlag.BEFORE_SWAP not in flags


def test_decodes_measured_bonding_curve_hook_flags():
    # 0x75a5...2aec -> 0x2aec, has BEFORE_SWAP_RETURNS_DELTA.
    flags = permissions("0x75a54357d9c78a2db19004a5fdc76c50f9242aec")
    assert flags == HookFlag(0x2AEC)
    assert is_bonding_curve(flags)


def test_fee_hook_is_not_a_bonding_curve():
    assert not is_bonding_curve(permissions("0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544"))


def test_bonding_curve_is_exactly_before_swap_returns_delta():
    assert is_bonding_curve(HookFlag(0x0008))
    assert not is_bonding_curve(HookFlag(0x0004))
    assert not is_bonding_curve(HookFlag(0x0000))


def test_ignores_all_bits_above_the_mask():
    # Only the low 14 bits are permissions; the rest of the address is noise.
    assert permissions("0xffffffffffffffffffffffffffffffffffff0080") == HookFlag(0x0080)


def test_zero_address_has_no_permissions():
    assert permissions("0x" + "00" * 20) == HookFlag(0)


def test_accepts_address_without_0x_prefix():
    assert permissions("4e3468951d49f2eea976ed0d6e75ffcb44a9a544") == HookFlag(0x2544)


@pytest.mark.parametrize("value", range(0, ALL_HOOK_MASK + 1))
def test_every_permission_value_round_trips(value):
    """All 16,384 values must decode; V4 permits any combination."""
    address = "0x" + f"{value:040x}"
    assert int(permissions(address)) == value


def test_mask_is_fourteen_bits():
    assert ALL_HOOK_MASK == 0x3FFF
    assert ALL_HOOK_MASK.bit_count() == 14


def test_every_callback_flag_maps_to_a_callback_name():
    # The four RETURNS_DELTA flags modify behaviour but have no callback.
    assert len(CALLBACK_FOR_FLAG) == 10
    assert CALLBACK_FOR_FLAG[HookFlag.BEFORE_SWAP] == "beforeSwap"
    assert HookFlag.BEFORE_SWAP_RETURNS_DELTA not in CALLBACK_FOR_FLAG
