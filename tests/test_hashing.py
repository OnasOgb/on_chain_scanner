from scanner.hashing import keccak, keccak_hex


def test_keccak_matches_known_empty_string_vector():
    # The canonical keccak-256 of b"" — NOT sha3-256, which differs.
    assert keccak_hex(b"") == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"


def test_keccak_returns_32_bytes():
    assert len(keccak(b"anything")) == 32
