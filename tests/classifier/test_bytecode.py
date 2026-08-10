from scanner.classifier.bytecode import Push, iter_pushes


def test_walks_a_simple_push_sequence():
    # PUSH1 0xaa, PUSH2 0xbbcc, STOP
    code = bytes([0x60, 0xAA, 0x61, 0xBB, 0xCC, 0x00])
    pushes = list(iter_pushes(code))
    assert pushes == [
        Push(op=0x60, width=1, offset=1, operand=b"\xaa"),
        Push(op=0x61, width=2, offset=3, operand=b"\xbb\xcc"),
    ]


def test_does_not_mistake_push_data_for_an_opcode():
    # PUSH2 0x6060 — the 0x60 bytes are DATA, not two more PUSH1 opcodes.
    code = bytes([0x61, 0x60, 0x60, 0x00])
    assert [p.width for p in iter_pushes(code)] == [2]


def test_push0_is_not_a_push_with_an_operand():
    # PUSH0 (0x5f) takes no operand and must not be yielded.
    assert list(iter_pushes(bytes([0x5F, 0x00]))) == []


def test_handles_operand_truncated_at_end_of_code():
    # PUSH32 with only 3 operand bytes available must not raise or over-read.
    code = bytes([0x7F, 0x01, 0x02, 0x03])
    (push,) = list(iter_pushes(code))
    assert push.width == 32
    assert push.operand == b"\x01\x02\x03"


def test_empty_code_yields_nothing():
    assert list(iter_pushes(b"")) == []


def test_real_hooks_contain_zero_push20_instructions(hook_code):
    # Measured against mainnet: the compiler embeds addresses as PUSH32
    # left-padded, never PUSH20. This is why Task 5 scans PUSH32.
    for name, code in hook_code.items():
        widths = {p.width for p in iter_pushes(code)}
        assert 20 not in widths, f"{name} unexpectedly contains a PUSH20"


def test_fixture_sizes_match_manifest(hook_code, manifest):
    for name, meta in manifest.items():
        assert len(hook_code[name]) == meta["bytes"]


from scanner.classifier.bytecode import (
    IHOOKS_CALLBACKS,
    embedded_addresses,
    hook_callbacks_present,
    references,
    selectors,
)

POOL_MANAGER = "0x8366a39cc670b4001a1121b8f6a443a643e40951"


def test_selectors_extracts_push4_operands():
    code = bytes([0x63, 0xDE, 0xAD, 0xBE, 0xEF, 0x63, 0x12, 0x34, 0x56, 0x78])
    assert selectors(code) == frozenset({b"\xde\xad\xbe\xef", b"\x12\x34\x56\x78"})


def test_selectors_ignores_other_push_widths():
    code = bytes([0x62, 0x01, 0x02, 0x03])  # PUSH3
    assert selectors(code) == frozenset()


def test_embedded_addresses_reads_left_padded_push32():
    # How the compiler actually embeds addresses — measured on mainnet.
    addr = bytes.fromhex(POOL_MANAGER.removeprefix("0x"))
    code = bytes([0x7F]) + bytes(12) + addr
    assert embedded_addresses(code) == frozenset({addr})


def test_embedded_addresses_reads_push20():
    addr = bytes.fromhex(POOL_MANAGER.removeprefix("0x"))
    assert embedded_addresses(bytes([0x73]) + addr) == frozenset({addr})


def test_embedded_addresses_ignores_push32_that_is_not_an_address():
    # High 12 bytes non-zero means it is a number, not a padded address.
    assert embedded_addresses(bytes([0x7F]) + bytes([0xFF] * 32)) == frozenset()


def test_every_real_hook_references_the_pool_manager(hook_code):
    # If this fails, the references_pool_manager signal is dead weight.
    for name, code in hook_code.items():
        assert references(code, POOL_MANAGER), f"{name} does not reference PoolManager"


def test_references_is_case_insensitive(hook_code):
    assert references(hook_code["fee_hook"], POOL_MANAGER.upper())


def test_references_rejects_an_unrelated_address(hook_code):
    assert not references(hook_code["fee_hook"], "0x" + "11" * 20)


def test_ihooks_callback_table_is_complete_and_verified():
    # Selectors verified present in three real mainnet hooks during design.
    assert len(IHOOKS_CALLBACKS) == 10
    assert IHOOKS_CALLBACKS["beforeSwap"] == bytes.fromhex("575e24b4")
    assert IHOOKS_CALLBACKS["afterSwap"] == bytes.fromhex("b47b2fb1")
    assert IHOOKS_CALLBACKS["beforeInitialize"] == bytes.fromhex("dc98354e")


def test_real_hooks_implement_all_ten_callbacks(hook_code):
    """BaseHook implements every callback and reverts on unpermitted ones, so
    an equality test against permission bits would reject every real hook.
    This is why score.py checks superset consistency instead."""
    for name, code in hook_code.items():
        assert hook_callbacks_present(code) == frozenset(IHOOKS_CALLBACKS), name


def test_hook_callbacks_present_is_empty_for_non_hook_code():
    assert hook_callbacks_present(bytes([0x60, 0x80, 0x60, 0x40])) == frozenset()
