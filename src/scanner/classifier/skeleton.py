"""Normalized bytecode identity.

Solidity writes `immutable` values directly into runtime bytecode, so two
deployments of the same contract differ. Measured on mainnet: two hooks were
byte-identical across 10,342 bytes except two 20-byte addresses, each embedded
inside a PUSH32 operand as `0x0000...0000<address>`.

Zeroing PUSH20 and PUSH32 operands neutralizes those without disturbing the
PUSH4 selectors the rest of the classifier depends on. Pure — no I/O.
"""

from __future__ import annotations

from dataclasses import dataclass

from scanner.classifier.bytecode import iter_pushes
from scanner.hashing import keccak_hex

# Widths wide enough to carry an address or a full word. Narrower pushes are
# jump targets, lengths, and selectors — normalizing those would over-merge.
NORMALIZED_WIDTHS = frozenset({20, 32})


@dataclass(frozen=True)
class Identity:
    length: int
    digest: str

    def __str__(self) -> str:
        return f"{self.length}:{self.digest}"


def strip_metadata(code: bytes) -> bytes:
    """Drop Solidity's trailing CBOR metadata, whose last two bytes hold its
    length. It embeds a hash of the source, so it changes when a comment does.

    Only strips when the candidate region actually starts with a CBOR map
    header -- a length field that merely satisfies the bounds check is not
    sufficient, since arbitrary trailing bytes (e.g. an appended hash with no
    CBOR envelope) can coincidentally produce an in-range length. Standard
    solc metadata is a CBOR map with 1-4 entries (ipfs/bzzr1 hash, optional
    solc version, optional experimental flag), so its header byte is always
    0xa1-0xa4.
    """
    if len(code) < 2:
        return code
    length = int.from_bytes(code[-2:], "big")
    if not (0 < length <= len(code) - 2):
        return code
    candidate_start = len(code) - length - 2
    if code[candidate_start] not in range(0xA1, 0xA5):  # CBOR map, 1-4 entries
        return code
    return code[:candidate_start]


def skeleton(code: bytes) -> bytes:
    """Runtime code with metadata stripped and wide PUSH operands zeroed.
    Length-preserving, so byte offsets stay meaningful."""
    body = bytearray(strip_metadata(code))
    for push in iter_pushes(bytes(body)):
        if push.width in NORMALIZED_WIDTHS:
            body[push.offset : push.offset + len(push.operand)] = bytes(len(push.operand))
    return bytes(body)


def identity(code: bytes) -> Identity:
    normalized = skeleton(code)
    return Identity(length=len(normalized), digest=keccak_hex(normalized))
