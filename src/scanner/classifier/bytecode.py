"""EVM bytecode walking. Pure — no I/O."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

PUSH1 = 0x60
PUSH32 = 0x7F
_PUSH_BASE = 0x5F  # PUSH0; width = opcode - PUSH_BASE


@dataclass(frozen=True)
class Push:
    op: int
    width: int
    offset: int  # index of the first operand byte
    operand: bytes  # shorter than `width` only if the code is truncated


def iter_pushes(code: bytes) -> Iterator[Push]:
    """Yield every PUSH1..PUSH32 in `code`, skipping operand bytes so push
    data is never misread as an opcode."""
    i = 0
    n = len(code)
    while i < n:
        op = code[i]
        i += 1
        if PUSH1 <= op <= PUSH32:
            width = op - _PUSH_BASE
            yield Push(op=op, width=width, offset=i, operand=code[i : i + width])
            i += width


# --- selector and constant extraction -------------------------------------

_SELECTOR_WIDTH = 4
_ADDRESS_WIDTH = 20
_WORD_WIDTH = 32

# Verified against three real mainnet hooks: all ten selectors were present in
# every one. Computed from the canonical IHooks signatures, where PoolKey is
# (address,address,uint24,int24,address).
IHOOKS_CALLBACKS: dict[str, bytes] = {
    "beforeInitialize": bytes.fromhex("dc98354e"),
    "afterInitialize": bytes.fromhex("6fe7e6eb"),
    "beforeAddLiquidity": bytes.fromhex("259982e5"),
    "afterAddLiquidity": bytes.fromhex("9f063efc"),
    "beforeRemoveLiquidity": bytes.fromhex("21d0ee70"),
    "afterRemoveLiquidity": bytes.fromhex("6c2bbe7e"),
    "beforeSwap": bytes.fromhex("575e24b4"),
    "afterSwap": bytes.fromhex("b47b2fb1"),
    "beforeDonate": bytes.fromhex("b6a8b0fa"),
    "afterDonate": bytes.fromhex("e1b4af69"),
}


def selectors(code: bytes) -> frozenset[bytes]:
    """Four-byte function selectors, read from PUSH4 operands as emitted by
    Solidity's dispatch table."""
    return frozenset(
        push.operand
        for push in iter_pushes(code)
        if push.width == _SELECTOR_WIDTH and len(push.operand) == _SELECTOR_WIDTH
    )


def embedded_addresses(code: bytes) -> frozenset[bytes]:
    """Addresses baked into runtime code, including constructor immutables.

    Measured on mainnet: five real hooks contained zero PUSH20 instructions and
    embedded addresses as PUSH32 `0x0000...0000<address>`. PUSH20 is handled
    too for contracts compiled differently.
    """
    found: set[bytes] = set()
    for push in iter_pushes(code):
        operand = push.operand
        if push.width == _ADDRESS_WIDTH and len(operand) == _ADDRESS_WIDTH:
            found.add(operand)
        elif (
            push.width == _WORD_WIDTH
            and len(operand) == _WORD_WIDTH
            and not any(operand[: _WORD_WIDTH - _ADDRESS_WIDTH])
        ):
            found.add(operand[_WORD_WIDTH - _ADDRESS_WIDTH :])
    return frozenset(found)


def references(code: bytes, address: str) -> bool:
    target = bytes.fromhex(address.lower().removeprefix("0x"))
    return target in embedded_addresses(code)


def hook_callbacks_present(code: bytes) -> frozenset[str]:
    found = selectors(code)
    return frozenset(name for name, sel in IHOOKS_CALLBACKS.items() if sel in found)
