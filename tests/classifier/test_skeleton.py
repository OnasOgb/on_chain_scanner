from scanner.classifier.skeleton import Identity, identity, skeleton, strip_metadata
from scanner.hashing import keccak_hex


def test_immutable_only_variants_collapse_to_one_identity(hook_code):
    """The whole point. pair_a and pair_b are the same contract deployed twice
    with different address immutables; they must share an identity."""
    assert identity(hook_code["pair_a"]) == identity(hook_code["pair_b"])


def test_raw_codehash_does_not_collapse_them(hook_code):
    """Proves the bug being fixed is real, so this test fails loudly if
    someone 'simplifies' identity back to a plain codehash."""
    assert keccak_hex(hook_code["pair_a"]) != keccak_hex(hook_code["pair_b"])


def test_genuinely_different_contracts_stay_apart(hook_code):
    assert identity(hook_code["pair_a"]) != identity(hook_code["distinct"])


def test_identity_matches_measured_values(hook_code):
    # Measured against mainnet during design. If normalization changes, this
    # tells you immediately rather than silently repartitioning the corpus.
    assert identity(hook_code["pair_a"]).length == 10289
    assert identity(hook_code["distinct"]).length == 6660


def test_all_fixtures_have_distinct_identities_except_the_pair(hook_code):
    ids = {name: identity(code) for name, code in hook_code.items()}
    assert ids["pair_a"] == ids["pair_b"]
    others = {n: i for n, i in ids.items() if n not in {"pair_a", "pair_b"}}
    assert len(set(others.values())) == len(others)
    assert ids["pair_a"] not in others.values()


def test_skeleton_preserves_code_length():
    # Zeroing operands must not change byte count, or offsets shift.
    code = bytes([0x7F]) + bytes(range(32)) + bytes([0x00])
    assert len(skeleton(code)) == len(code)


def test_skeleton_zeroes_push32_operands():
    code = bytes([0x7F]) + bytes([0xAB] * 32)
    assert skeleton(code) == bytes([0x7F]) + bytes(32)


def test_skeleton_zeroes_push20_operands():
    code = bytes([0x73]) + bytes([0xCD] * 20)
    assert skeleton(code) == bytes([0x73]) + bytes(20)


def test_skeleton_preserves_push4_selectors():
    # Selector extraction depends on PUSH4 surviving normalization.
    code = bytes([0x63, 0xDE, 0xAD, 0xBE, 0xEF])
    assert skeleton(code) == code


def test_skeleton_preserves_small_pushes():
    code = bytes([0x60, 0x80, 0x61, 0x01, 0x02])
    assert skeleton(code) == code


def test_strip_metadata_removes_trailing_cbor():
    body = bytes([0x60, 0x01, 0x00])
    meta = bytes([0xAA] * 10)
    code = body + meta + len(meta).to_bytes(2, "big")
    assert strip_metadata(code) == body


def test_strip_metadata_leaves_code_without_valid_trailer():
    code = bytes([0x60, 0x01, 0xFF, 0xFF])  # claimed length overruns the code
    assert strip_metadata(code) == code


def test_strip_metadata_handles_tiny_input():
    assert strip_metadata(b"") == b""
    assert strip_metadata(b"\x60") == b"\x60"


def test_identity_str_is_stable_and_readable(hook_code):
    ident = identity(hook_code["distinct"])
    assert str(ident) == f"{ident.length}:{ident.digest}"


def test_empty_code_has_an_identity_but_zero_length():
    assert identity(b"") == Identity(length=0, digest=keccak_hex(b""))
