"""Uniswap V4 hook permissions.

V4 requires `hookAddress & 0x3FFF == permissions`, so hook addresses are
CREATE2-mined and the low 14 bits are self-describing. PoolManager enforces
this at pool initialization, which makes decoding reliable for any address
already observed as a hook.

It is weak on its own for a freshly deployed contract: 3473 of 16384 random
values (21%) have five or fewer bits set, so low popcount alone proves little.
Scored, never decisive — see score.py. Pure — no I/O.
"""

from __future__ import annotations

from enum import IntFlag

ALL_HOOK_MASK = 0x3FFF


class HookFlag(IntFlag):
    BEFORE_INITIALIZE = 1 << 13
    AFTER_INITIALIZE = 1 << 12
    BEFORE_ADD_LIQUIDITY = 1 << 11
    AFTER_ADD_LIQUIDITY = 1 << 10
    BEFORE_REMOVE_LIQUIDITY = 1 << 9
    AFTER_REMOVE_LIQUIDITY = 1 << 8
    BEFORE_SWAP = 1 << 7
    AFTER_SWAP = 1 << 6
    BEFORE_DONATE = 1 << 5
    AFTER_DONATE = 1 << 4
    BEFORE_SWAP_RETURNS_DELTA = 1 << 3
    AFTER_SWAP_RETURNS_DELTA = 1 << 2
    AFTER_ADD_LIQUIDITY_RETURNS_DELTA = 1 << 1
    AFTER_REMOVE_LIQUIDITY_RETURNS_DELTA = 1 << 0


CALLBACK_FOR_FLAG: dict[HookFlag, str] = {
    HookFlag.BEFORE_INITIALIZE: "beforeInitialize",
    HookFlag.AFTER_INITIALIZE: "afterInitialize",
    HookFlag.BEFORE_ADD_LIQUIDITY: "beforeAddLiquidity",
    HookFlag.AFTER_ADD_LIQUIDITY: "afterAddLiquidity",
    HookFlag.BEFORE_REMOVE_LIQUIDITY: "beforeRemoveLiquidity",
    HookFlag.AFTER_REMOVE_LIQUIDITY: "afterRemoveLiquidity",
    HookFlag.BEFORE_SWAP: "beforeSwap",
    HookFlag.AFTER_SWAP: "afterSwap",
    HookFlag.BEFORE_DONATE: "beforeDonate",
    HookFlag.AFTER_DONATE: "afterDonate",
}


def permissions(address: str) -> HookFlag:
    return HookFlag(int(address.removeprefix("0x"), 16) & ALL_HOOK_MASK)


def is_bonding_curve(flags: HookFlag) -> bool:
    """BEFORE_SWAP_RETURNS_DELTA means the hook prices the swap itself rather
    than the AMM curve — which is what a bonding curve launchpad does. The
    strongest single launchpad tell measured on this chain."""
    return HookFlag.BEFORE_SWAP_RETURNS_DELTA in flags
