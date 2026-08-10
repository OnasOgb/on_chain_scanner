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
