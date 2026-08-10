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
