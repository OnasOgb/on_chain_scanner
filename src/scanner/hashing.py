"""Keccak-256. Note this is NOT hashlib.sha3_256 — the padding differs."""

from Crypto.Hash import keccak as _keccak


def keccak(data: bytes) -> bytes:
    h = _keccak.new(digest_bits=256)
    h.update(data)
    return h.digest()


def keccak_hex(data: bytes) -> str:
    return keccak(data).hex()
