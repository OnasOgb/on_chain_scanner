import pytest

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


# Full digests, computed by running the fixed strip_metadata/identity against
# the real fixture files (not guessed). Pinning length alone let a truncation
# bug survive 11 task reviews: a mangled skeleton with the right length would
# still have passed the old assertions above. Pinning the digest closes that
# gap -- any future change to skeleton normalization must show its work here.
_EXPECTED_IDENTITIES = {
    "pair_a": (10289, "66ec05e1cc0db80a5ee0c4a477eb978f0ed3214a52c05913da0ae8c51d011442"),
    "pair_b": (10289, "66ec05e1cc0db80a5ee0c4a477eb978f0ed3214a52c05913da0ae8c51d011442"),
    "distinct": (6660, "5093b1e0e624e05956e44943f17c47eaceae3bc9b11aad1f504c0948477a4092"),
    "curve_hook": (13874, "98460c0755354fc1f7d65b4e0fd12048136849facd75511a77655b6b431afe29"),
    "fee_hook": (25533, "4f47181efdc127500e8a83b3d4050e620180811b56c35ea5784b8728bae0dbe0"),
}


@pytest.mark.parametrize("name", sorted(_EXPECTED_IDENTITIES))
def test_identity_digest_pinned_for_every_fixture(hook_code, name):
    length, digest = _EXPECTED_IDENTITIES[name]
    ident = identity(hook_code[name])
    assert (ident.length, ident.digest) == (length, digest)


def test_fee_hook_lacks_a_cbor_trailer_and_is_left_unstripped(hook_code):
    """Regression test for the truncation bug: fee_hook's last two bytes
    (0x53b3 = 21427) satisfy strip_metadata's old bounds check but do not
    point at a CBOR map header, so the region is not real metadata. The old
    implementation removed 21,429 of fee_hook's 25,533 bytes; the fixed
    implementation must leave it fully intact."""
    code = hook_code["fee_hook"]
    assert strip_metadata(code) == code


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
    # 0xA1 is a real CBOR map-with-1-entry header, as solc actually emits;
    # arbitrary bytes are not enough now that strip_metadata checks for one.
    meta = bytes([0xA1]) + bytes([0xAA] * 9)
    code = body + meta + len(meta).to_bytes(2, "big")
    assert strip_metadata(code) == body


def test_strip_metadata_leaves_trailing_bytes_that_are_not_a_cbor_map():
    """A length field that merely satisfies the bounds check is not enough --
    the region it points at must also look like CBOR. This is the exact shape
    of the bug that over-truncated fee_hook: a plausible in-range length with
    no CBOR envelope underneath it."""
    body = bytes([0x60, 0x01, 0x00])
    not_cbor = bytes([0xFE]) + bytes([0xAB] * 9)  # 0xFE is not a CBOR map header
    code = body + not_cbor + len(not_cbor).to_bytes(2, "big")
    assert strip_metadata(code) == code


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
