# Launchpad Surveillance — Phases 0–2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a pure launchpad classifier and a log-driven backfill that scans all 32.34M blocks of Robinhood Chain history, then prove the classifier recovers known launchpads before any live code is written.

**Architecture:** A pure, I/O-free `classifier/` package is the core: bytes in, verdict out. A thin async JSON-RPC layer feeds it from `eth_getLogs` (PoolManager `Initialize`) plus `eth_getCode`. Results land in SQLite. The final task is a calibration gate that fails loudly if the classifier does not recover the top-10 known launchpads.

**Tech Stack:** Python 3.14, uv, asyncio, httpx, pycryptodome (keccak), python-dotenv, sqlite3 (stdlib), pytest + pytest-asyncio.

**Spec:** `docs/superpowers/specs/2026-08-10-launchpad-surveillance-design.md`

**Scope note:** This plan ends at the Phase 2 calibration gate. Phases 3–5 (live provider WS, sequencer feed, alerts) get a separate plan written *after* calibration produces real thresholds and a real novel-identity rate. Building them now would mean building against unknown numbers.

## Global Constraints

- Python **3.14** (`requires-python = ">=3.14"`). `python3.14` is on PATH; `uv` 0.10.9 is installed.
- **`src/` layout.** All importable code under `src/scanner/`. Package name `scanner`.
- **`classifier/` must remain pure** — no network, no filesystem, no clock. Any test under `tests/classifier/` that needs I/O is a design error.
- **No credentials in the repo.** Endpoints come from `.env` (gitignored). `.env.example` documents the shape. Never hardcode a QuickNode URL in source, tests, or commit messages.
- **Endpoint split is mandatory** (measured, see spec §3):
  - Backfill `eth_getLogs` → `PUBLIC_RPC` (unlimited block range, 10k-result cap)
  - `eth_getCode` → `QUICKNODE_HTTPS` (`eth_getLogs` there is capped at a **5-block** range and is unusable for backfill)
  - Public RPC requires a non-default `User-Agent` header or it returns **403**, and 429s above roughly 2–5 req/s.
- **Verified constants** (measured against mainnet — do not re-derive, do not guess):
  - PoolManager: `0x8366a39cc670b4001a1121b8f6a443a643e40951`
  - `Initialize` topic0: `0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438`
  - Addresses are embedded as **PUSH32 left-padded**, never PUSH20. Five real hooks contained **zero** PUSH20 instructions.
- **Commit after every task.** Branch is `design/launchpad-surveillance`.

---

### Task 1: Project scaffold and configuration

**Files:**
- Create: `pyproject.toml`, `src/scanner/__init__.py`, `src/scanner/config.py`, `src/scanner/hashing.py`
- Test: `tests/test_config.py`, `tests/test_hashing.py`

**Interfaces:**
- Consumes: nothing (first task)
- Produces: `scanner.config.Config` with `.load()` classmethod and fields `public_rpc: str`, `quicknode_https: str`, `pool_manager: str`, `initialize_topic: str`, `db_path: Path`, `score_weights: dict[str, int]`, `launchpad_threshold: int`, `candidate_threshold: int`, `launchpad_selectors: frozenset[bytes]`; `scanner.hashing.keccak(data: bytes) -> bytes` and `keccak_hex(data: bytes) -> str`

- [ ] **Step 1: Create `pyproject.toml`**

```toml
[project]
name = "scanner"
version = "0.1.0"
requires-python = ">=3.14"
dependencies = [
    "httpx>=0.27",
    "pycryptodome>=3.20",
    "python-dotenv>=1.0",
]

[project.optional-dependencies]
dev = ["pytest>=8.0", "pytest-asyncio>=0.24"]

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.hatch.build.targets.wheel]
packages = ["src/scanner"]

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]
pythonpath = ["src"]
```

- [ ] **Step 2: Install and verify the toolchain**

```bash
uv venv --python 3.14
uv pip install -e ".[dev]"
uv run pytest --version
```
Expected: pytest version prints without error.

- [ ] **Step 3: Write the failing tests**

`tests/test_hashing.py`:
```python
from scanner.hashing import keccak, keccak_hex


def test_keccak_matches_known_empty_string_vector():
    # The canonical keccak-256 of b"" — NOT sha3-256, which differs.
    assert keccak_hex(b"") == "c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470"


def test_keccak_returns_32_bytes():
    assert len(keccak(b"anything")) == 32
```

`tests/test_config.py`:
```python
from pathlib import Path

from scanner.config import Config


def test_load_reads_endpoints_from_env(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    cfg = Config.load(db_path=tmp_path / "s.db")
    assert cfg.public_rpc == "https://public.example"
    assert cfg.quicknode_https == "https://paid.example"


def test_verified_chain_constants_are_present(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    cfg = Config.load(db_path=tmp_path / "s.db")
    assert cfg.pool_manager == "0x8366a39cc670b4001a1121b8f6a443a643e40951"
    assert cfg.initialize_topic == (
        "0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438"
    )


def test_missing_endpoint_raises_with_actionable_message(tmp_path, monkeypatch):
    monkeypatch.delenv("PUBLIC_RPC", raising=False)
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    try:
        Config.load(db_path=tmp_path / "s.db")
    except ValueError as exc:
        assert "PUBLIC_RPC" in str(exc)
        assert ".env" in str(exc)
    else:
        raise AssertionError("expected ValueError for missing PUBLIC_RPC")


def test_launchpad_selectors_default_empty(tmp_path, monkeypatch):
    # Intentionally empty: discriminative selectors are mined from the labelled
    # corpus in Task 11, not guessed up front.
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    assert Config.load(db_path=tmp_path / "s.db").launchpad_selectors == frozenset()
```

- [ ] **Step 4: Run tests to verify they fail**

Run: `uv run pytest tests/test_config.py tests/test_hashing.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.config'`

- [ ] **Step 5: Implement `src/scanner/hashing.py`**

```python
"""Keccak-256. Note this is NOT hashlib.sha3_256 — the padding differs."""

from Crypto.Hash import keccak as _keccak


def keccak(data: bytes) -> bytes:
    h = _keccak.new(digest_bits=256)
    h.update(data)
    return h.digest()


def keccak_hex(data: bytes) -> str:
    return keccak(data).hex()
```

- [ ] **Step 6: Implement `src/scanner/config.py`**

```python
"""Runtime configuration. Endpoints come from .env; chain constants are
measured values from the design spec and are not user-configurable."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

POOL_MANAGER = "0x8366a39cc670b4001a1121b8f6a443a643e40951"
INITIALIZE_TOPIC = "0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438"

# Starting weights. Calibrated against the labelled corpus in Task 11.
DEFAULT_WEIGHTS: dict[str, int] = {
    "bonding_curve": 50,
    "observed_as_hook": 25,
    "references_pool_manager": 20,
    "implements_hook_interface": 15,
    "launchpad_selector": 8,
    "launchpad_selector_cap": 24,
    "permissions_inconsistent": -40,
    # Minimum IHooks callbacks present to count as implementing the interface.
    # Lives here, not as a module constant, so Task 11 can calibrate it without
    # a code change.
    "hook_interface_min_callbacks": 8,
}


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(
            f"{name} is not set. Copy .env.example to .env and fill it in."
        )
    return value


@dataclass(frozen=True)
class Config:
    public_rpc: str
    quicknode_https: str
    db_path: Path
    pool_manager: str = POOL_MANAGER
    initialize_topic: str = INITIALIZE_TOPIC
    launchpad_threshold: int = 60
    candidate_threshold: int = 30
    launchpad_selectors: frozenset[bytes] = frozenset()
    score_weights: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))

    @classmethod
    def load(cls, db_path: Path | None = None) -> Config:
        load_dotenv()
        return cls(
            public_rpc=_require("PUBLIC_RPC"),
            quicknode_https=_require("QUICKNODE_HTTPS"),
            db_path=db_path or Path("scanner.db"),
        )
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `uv run pytest tests/test_config.py tests/test_hashing.py -v`
Expected: 6 passed

- [ ] **Step 8: Commit**

```bash
git add pyproject.toml src/scanner/__init__.py src/scanner/config.py src/scanner/hashing.py tests/test_config.py tests/test_hashing.py
git commit -m "feat: project scaffold, config, and keccak-256 helper"
```

---

### Task 2: Bytecode fixtures and the opcode walker

Every later classifier task depends on walking EVM bytecode correctly. Naive scanning for byte patterns is wrong — PUSH operands must be skipped or a `0x60` byte inside push data gets misread as an opcode.

**Files:**
- Create: `scripts/capture_fixtures.py`, `src/scanner/classifier/__init__.py`, `src/scanner/classifier/bytecode.py`
- Create: `tests/fixtures/hooks/*.hex`, `tests/fixtures/hooks/manifest.json`
- Create: `tests/conftest.py` (repo-root `tests/`, shared by all later tasks)
- Test: `tests/classifier/test_bytecode.py`

**Interfaces:**
- Consumes: nothing from earlier tasks
- Produces: `scanner.classifier.bytecode.Push` (frozen dataclass: `op: int`, `width: int`, `offset: int`, `operand: bytes`) and `iter_pushes(code: bytes) -> Iterator[Push]`

- [ ] **Step 1: Write the fixture capture script**

`scripts/capture_fixtures.py`:
```python
"""Capture real hook bytecode as test fixtures. Run once; fixtures are committed
so the classifier test suite needs no network."""

from __future__ import annotations

import json
import os
import urllib.request
from pathlib import Path

from dotenv import load_dotenv

# Five real hooks, chosen for what they prove:
#   pair_a / pair_b  — identical code, differing only in address immutables
#   distinct         — genuinely different contract, must not collapse into the pair
#   fee_hook         — 233 pools, largest launchpad by pool count
#   curve_hook       — BEFORE_SWAP_RETURNS_DELTA set (bonding curve)
FIXTURES = {
    "pair_a": "0x441f773b3bb1ed4c6457d0528624112e43c02acc",
    "pair_b": "0x778b0c4eea7d35d66513b587ba87fc9084b0eacc",
    "distinct": "0x14bcc18fdb0e7a427122b9c2f1a40ff7d63eaacc",
    "fee_hook": "0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544",
    "curve_hook": "0x75a54357d9c78a2db19004a5fdc76c50f9242aec",
}

OUT = Path(__file__).parent.parent / "tests" / "fixtures" / "hooks"


def get_code(url: str, address: str) -> str:
    payload = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "eth_getCode", "params": [address, "latest"]}
    ).encode()
    req = urllib.request.Request(
        url, payload, {"Content-Type": "application/json", "User-Agent": "scanner/0.1"}
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.load(resp)["result"]


def main() -> None:
    load_dotenv()
    url = os.environ["QUICKNODE_HTTPS"]
    OUT.mkdir(parents=True, exist_ok=True)
    manifest = {}
    for name, address in FIXTURES.items():
        code = get_code(url, address)
        (OUT / f"{name}.hex").write_text(code)
        manifest[name] = {"address": address, "bytes": (len(code) - 2) // 2}
        print(f"{name:<12} {address} {(len(code) - 2) // 2} bytes")
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run the capture script**

```bash
uv run python scripts/capture_fixtures.py
```
Expected output (byte counts must match exactly — these are measured values):
```
pair_a       0x441f773b3bb1ed4c6457d0528624112e43c02acc 10342 bytes
pair_b       0x778b0c4eea7d35d66513b587ba87fc9084b0eacc 10342 bytes
distinct     0x14bcc18fdb0e7a427122b9c2f1a40ff7d63eaacc 6713 bytes
fee_hook     0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544 25533 bytes
curve_hook   0x75a54357d9c78a2db19004a5fdc76c50f9242aec 13927 bytes
```

- [ ] **Step 3: Write the failing test**

`tests/conftest.py` — **note the location: the repo-root `tests/` directory, not `tests/classifier/`.** pytest scopes conftest fixtures to their own directory and below, and Tasks 10 and 11 use `hook_code` from `tests/sources/` and `tests/test_calibrate.py`. Putting it under `tests/classifier/` makes those later tests fail with `fixture 'hook_code' not found`.

```python
import json
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "hooks"


@pytest.fixture(scope="session")
def hook_code() -> dict[str, bytes]:
    return {
        path.stem: bytes.fromhex(path.read_text().strip().removeprefix("0x"))
        for path in FIXTURES.glob("*.hex")
    }


@pytest.fixture(scope="session")
def manifest() -> dict:
    return json.loads((FIXTURES / "manifest.json").read_text())
```

`tests/classifier/test_bytecode.py`:
```python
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
```

- [ ] **Step 4: Run tests to verify they fail**

Run: `uv run pytest tests/classifier/test_bytecode.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.classifier'`

- [ ] **Step 5: Implement `src/scanner/classifier/bytecode.py`**

```python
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
```

Create `src/scanner/classifier/__init__.py` as an empty file.

- [ ] **Step 6: Run tests to verify they pass**

Run: `uv run pytest tests/classifier/test_bytecode.py -v`
Expected: 7 passed

- [ ] **Step 7: Commit**

```bash
git add scripts/capture_fixtures.py src/scanner/classifier/ tests/conftest.py tests/classifier/ tests/fixtures/
git commit -m "feat: EVM opcode walker with real hook bytecode fixtures"
```

---

### Task 3: Skeleton normalization — the identity fix

This is the load-bearing task. Raw codehash cannot identify a launchpad: Solidity bakes `immutable` values into runtime bytecode, so a per-token hook produces a unique codehash per launch and "novel codehash" alerts fire once per *token* instead of once per *launchpad*.

**Files:**
- Create: `src/scanner/classifier/skeleton.py`
- Test: `tests/classifier/test_skeleton.py`

**Interfaces:**
- Consumes: `scanner.classifier.bytecode.iter_pushes`, `scanner.hashing.keccak_hex`
- Produces: `Identity` (frozen dataclass: `length: int`, `digest: str`, with `__str__` → `"{length}:{digest}"`), `strip_metadata(code: bytes) -> bytes`, `skeleton(code: bytes) -> bytes`, `identity(code: bytes) -> Identity`

- [ ] **Step 1: Write the failing test**

`tests/classifier/test_skeleton.py`:
```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/classifier/test_skeleton.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.classifier.skeleton'`

- [ ] **Step 3: Implement `src/scanner/classifier/skeleton.py`**

```python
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
    length. It embeds a hash of the source, so it changes when a comment does."""
    if len(code) < 2:
        return code
    length = int.from_bytes(code[-2:], "big")
    if 0 < length <= len(code) - 2:
        return code[: -(length + 2)]
    return code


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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/classifier/test_skeleton.py -v`
Expected: 15 passed

- [ ] **Step 5: Commit**

```bash
git add src/scanner/classifier/skeleton.py tests/classifier/test_skeleton.py
git commit -m "feat: skeleton normalization so immutable variants share an identity"
```

---

### Task 4: Uniswap V4 hook permission flags

**Files:**
- Create: `src/scanner/classifier/hookflags.py`
- Test: `tests/classifier/test_hookflags.py`

**Interfaces:**
- Consumes: nothing from earlier tasks
- Produces: `HookFlag` (an `IntFlag` with 14 members), `ALL_HOOK_MASK = 0x3FFF`, `permissions(address: str) -> HookFlag`, `is_bonding_curve(flags: HookFlag) -> bool`, `CALLBACK_FOR_FLAG: dict[HookFlag, str]`

- [ ] **Step 1: Write the failing test**

`tests/classifier/test_hookflags.py`:
```python
import pytest

from scanner.classifier.hookflags import (
    ALL_HOOK_MASK,
    CALLBACK_FOR_FLAG,
    HookFlag,
    is_bonding_curve,
    permissions,
)


def test_decodes_measured_fee_hook_flags():
    # 0x4e34...a544 -> 0x2544, observed serving 233 pools on mainnet.
    flags = permissions("0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544")
    assert flags == HookFlag(0x2544)
    assert HookFlag.BEFORE_INITIALIZE in flags
    assert HookFlag.AFTER_SWAP in flags
    assert HookFlag.AFTER_SWAP_RETURNS_DELTA in flags
    assert HookFlag.BEFORE_SWAP not in flags


def test_decodes_measured_bonding_curve_hook_flags():
    # 0x75a5...2aec -> 0x2aec, has BEFORE_SWAP_RETURNS_DELTA.
    flags = permissions("0x75a54357d9c78a2db19004a5fdc76c50f9242aec")
    assert flags == HookFlag(0x2AEC)
    assert is_bonding_curve(flags)


def test_fee_hook_is_not_a_bonding_curve():
    assert not is_bonding_curve(permissions("0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544"))


def test_bonding_curve_is_exactly_before_swap_returns_delta():
    assert is_bonding_curve(HookFlag(0x0008))
    assert not is_bonding_curve(HookFlag(0x0004))
    assert not is_bonding_curve(HookFlag(0x0000))


def test_ignores_all_bits_above_the_mask():
    # Only the low 14 bits are permissions; the rest of the address is noise.
    assert permissions("0xffffffffffffffffffffffffffffffffffff0080") == HookFlag(0x0080)


def test_zero_address_has_no_permissions():
    assert permissions("0x" + "00" * 20) == HookFlag(0)


def test_accepts_address_without_0x_prefix():
    assert permissions("4e3468951d49f2eea976ed0d6e75ffcb44a9a544") == HookFlag(0x2544)


@pytest.mark.parametrize("value", range(0, ALL_HOOK_MASK + 1))
def test_every_permission_value_round_trips(value):
    """All 16,384 values must decode; V4 permits any combination."""
    address = "0x" + f"{value:040x}"
    assert int(permissions(address)) == value


def test_mask_is_fourteen_bits():
    assert ALL_HOOK_MASK == 0x3FFF
    assert ALL_HOOK_MASK.bit_count() == 14


def test_every_callback_flag_maps_to_a_callback_name():
    # The four RETURNS_DELTA flags modify behaviour but have no callback.
    assert len(CALLBACK_FOR_FLAG) == 10
    assert CALLBACK_FOR_FLAG[HookFlag.BEFORE_SWAP] == "beforeSwap"
    assert HookFlag.BEFORE_SWAP_RETURNS_DELTA not in CALLBACK_FOR_FLAG
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/classifier/test_hookflags.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.classifier.hookflags'`

- [ ] **Step 3: Implement `src/scanner/classifier/hookflags.py`**

```python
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
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/classifier/test_hookflags.py -v`
Expected: 16,393 passed (the parametrized case contributes 16,384)

- [ ] **Step 5: Commit**

```bash
git add src/scanner/classifier/hookflags.py tests/classifier/test_hookflags.py
git commit -m "feat: V4 hook permission flag decoding"
```

---

### Task 5: Selector and embedded-address extraction

**Files:**
- Modify: `src/scanner/classifier/bytecode.py` (append; do not disturb `iter_pushes`)
- Test: `tests/classifier/test_bytecode.py` (append)

**Interfaces:**
- Consumes: `iter_pushes` from Task 2
- Produces: `selectors(code: bytes) -> frozenset[bytes]`, `embedded_addresses(code: bytes) -> frozenset[bytes]`, `references(code: bytes, address: str) -> bool`, `IHOOKS_CALLBACKS: dict[str, bytes]`, `hook_callbacks_present(code: bytes) -> frozenset[str]`

- [ ] **Step 1: Write the failing test**

Append to `tests/classifier/test_bytecode.py`:
```python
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
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/classifier/test_bytecode.py -v`
Expected: FAIL — `ImportError: cannot import name 'selectors'`

- [ ] **Step 3: Append to `src/scanner/classifier/bytecode.py`**

```python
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
    target = bytes.fromhex(address.removeprefix("0x").lower())
    return target in embedded_addresses(code)


def hook_callbacks_present(code: bytes) -> frozenset[str]:
    found = selectors(code)
    return frozenset(name for name, sel in IHOOKS_CALLBACKS.items() if sel in found)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/classifier/test_bytecode.py -v`
Expected: 18 passed

- [ ] **Step 5: Commit**

```bash
git add src/scanner/classifier/bytecode.py tests/classifier/test_bytecode.py
git commit -m "feat: selector and embedded-address extraction from runtime code"
```

---

### Task 6: Signal extraction and scoring

**Files:**
- Create: `src/scanner/classifier/score.py`
- Test: `tests/classifier/test_score.py`

**Interfaces:**
- Consumes: `Identity`/`identity`, `HookFlag`/`permissions`/`is_bonding_curve`/`CALLBACK_FOR_FLAG`, `hook_callbacks_present`/`references`/`selectors`, `Config.score_weights`
- Produces: `Label` (str enum: `LAUNCHPAD`, `CANDIDATE`, `IGNORE`), `Signals` (frozen dataclass), `Verdict` (frozen dataclass: `identity`, `label`, `score`, `signals`, `reasons: tuple[str, ...]`), `extract_signals(code, address, *, observed_as_hook, pool_manager, launchpad_selectors) -> Signals`, `classify(code, address, *, observed_as_hook, config) -> Verdict`

- [ ] **Step 1: Write the failing test**

`tests/classifier/test_score.py`:
```python
import pytest

from scanner.classifier.hookflags import HookFlag
from scanner.classifier.score import Label, classify, extract_signals
from scanner.config import Config

POOL_MANAGER = "0x8366a39cc670b4001a1121b8f6a443a643e40951"
CURVE_HOOK = "0x75a54357d9c78a2db19004a5fdc76c50f9242aec"
FEE_HOOK = "0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544"


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    return Config.load(db_path=tmp_path / "s.db")


def test_extracts_signals_from_a_real_bonding_curve_hook(hook_code):
    signals = extract_signals(
        hook_code["curve_hook"],
        CURVE_HOOK,
        observed_as_hook=True,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=frozenset(),
    )
    assert signals.bonding_curve is True
    assert signals.references_pool_manager is True
    assert signals.observed_as_hook is True
    assert signals.hook_callbacks_present == 10
    assert signals.permissions == HookFlag(0x2AEC)


def test_permissions_consistent_when_all_claimed_callbacks_exist(hook_code):
    # Real hooks implement all ten, so every claimed permission is backed.
    signals = extract_signals(
        hook_code["fee_hook"],
        FEE_HOOK,
        observed_as_hook=True,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=frozenset(),
    )
    assert signals.permissions_consistent is True


def test_permissions_inconsistent_when_callbacks_are_missing():
    # Address claims BEFORE_SWAP but the code implements nothing.
    signals = extract_signals(
        bytes([0x60, 0x80]),
        "0x" + "00" * 19 + "80",
        observed_as_hook=False,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=frozenset(),
    )
    assert signals.permissions_consistent is False


def test_real_bonding_curve_hook_classifies_as_launchpad(hook_code, config):
    verdict = classify(hook_code["curve_hook"], CURVE_HOOK, observed_as_hook=True, config=config)
    assert verdict.label is Label.LAUNCHPAD
    assert "bonding_curve" in verdict.reasons


def test_largest_fee_hook_classifies_at_least_as_candidate(hook_code, config):
    # 233 pools on mainnet. Not a bonding curve, so it should still clear
    # CANDIDATE on the hook + PoolManager + interface signals alone.
    verdict = classify(hook_code["fee_hook"], FEE_HOOK, observed_as_hook=True, config=config)
    assert verdict.label in {Label.LAUNCHPAD, Label.CANDIDATE}


def test_trivial_non_hook_code_is_ignored(config):
    verdict = classify(bytes([0x60, 0x80, 0x60, 0x40]), "0x" + "00" * 20,
                       observed_as_hook=False, config=config)
    assert verdict.label is Label.IGNORE


def test_empty_code_is_ignored(config):
    verdict = classify(b"", "0x" + "00" * 20, observed_as_hook=False, config=config)
    assert verdict.label is Label.IGNORE
    assert verdict.score == 0


def test_score_is_never_negative(config):
    # An inconsistent-permissions penalty must not produce a negative score.
    verdict = classify(bytes([0x60, 0x80]), "0x" + "00" * 19 + "80",
                       observed_as_hook=False, config=config)
    assert verdict.score >= 0


def test_reasons_explain_the_score(hook_code, config):
    verdict = classify(hook_code["curve_hook"], CURVE_HOOK, observed_as_hook=True, config=config)
    assert verdict.reasons
    assert all(isinstance(r, str) for r in verdict.reasons)


def test_launchpad_selector_hits_are_capped(hook_code, config):
    """Feed every selector in the contract as "launchpad verbs" and score it
    through the real path. This must fail if the min() cap is removed from
    score_signals — do not route it through classify(), whose config carries
    an empty launchpad_selectors set and would score zero selector points."""
    from scanner.classifier.bytecode import selectors as all_selectors
    from scanner.classifier.score import score_signals

    weights = config.score_weights
    baseline = extract_signals(
        hook_code["fee_hook"], FEE_HOOK, observed_as_hook=True,
        pool_manager=POOL_MANAGER, launchpad_selectors=frozenset(),
    )
    inflated = extract_signals(
        hook_code["fee_hook"], FEE_HOOK, observed_as_hook=True,
        pool_manager=POOL_MANAGER,
        launchpad_selectors=all_selectors(hook_code["fee_hook"]),
    )
    hits = len(inflated.launchpad_selector_hits)
    assert hits > 3
    assert weights["launchpad_selector"] * hits > weights["launchpad_selector_cap"]

    base_score, _ = score_signals(baseline, weights)
    capped_score, _ = score_signals(inflated, weights)
    assert capped_score - base_score == weights["launchpad_selector_cap"]


def test_identity_is_carried_on_the_verdict(hook_code, config):
    from scanner.classifier.skeleton import identity

    verdict = classify(hook_code["pair_a"], "0x441f773b3bb1ed4c6457d0528624112e43c02acc",
                       observed_as_hook=True, config=config)
    assert verdict.identity == identity(hook_code["pair_a"])
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/classifier/test_score.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.classifier.score'`

- [ ] **Step 3: Implement `src/scanner/classifier/score.py`**

```python
"""Signal extraction and scoring. Pure — no I/O.

No signal is individually decisive. Hook permission bits are self-describing
but weak alone on a fresh deploy (21% of random addresses have five or fewer of
the low 14 bits set). Bonding-curve pricing is the strongest single tell.
Weights and thresholds live in Config so calibration does not require a rewrite.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from scanner.classifier.bytecode import hook_callbacks_present, references, selectors
from scanner.classifier.hookflags import CALLBACK_FOR_FLAG, HookFlag, is_bonding_curve, permissions
from scanner.classifier.skeleton import Identity, identity
from scanner.config import Config


class Label(StrEnum):
    LAUNCHPAD = "LAUNCHPAD"
    CANDIDATE = "CANDIDATE"
    IGNORE = "IGNORE"


@dataclass(frozen=True)
class Signals:
    identity: Identity
    permissions: HookFlag
    bonding_curve: bool
    hook_callbacks_present: int
    permissions_consistent: bool
    references_pool_manager: bool
    launchpad_selector_hits: frozenset[bytes]
    observed_as_hook: bool


@dataclass(frozen=True)
class Verdict:
    identity: Identity
    label: Label
    score: int
    signals: Signals
    reasons: tuple[str, ...]


def extract_signals(
    code: bytes,
    address: str,
    *,
    observed_as_hook: bool,
    pool_manager: str,
    launchpad_selectors: frozenset[bytes],
) -> Signals:
    flags = permissions(address)
    implemented = hook_callbacks_present(code)

    # Superset consistency, never equality: BaseHook implements all ten
    # callbacks and reverts on unpermitted ones, so equality rejects real hooks.
    # Verified on mainnet — three hooks with different flags all implemented ten.
    consistent = all(
        CALLBACK_FOR_FLAG[flag] in implemented
        for flag in CALLBACK_FOR_FLAG
        if flag in flags
    )

    return Signals(
        identity=identity(code),
        permissions=flags,
        bonding_curve=is_bonding_curve(flags),
        hook_callbacks_present=len(implemented),
        permissions_consistent=consistent,
        references_pool_manager=references(code, pool_manager) if code else False,
        launchpad_selector_hits=frozenset(selectors(code) & launchpad_selectors),
        observed_as_hook=observed_as_hook,
    )


def score_signals(signals: Signals, weights: dict[str, int]) -> tuple[int, tuple[str, ...]]:
    total = 0
    reasons: list[str] = []

    if signals.bonding_curve:
        total += weights["bonding_curve"]
        reasons.append("bonding_curve")
    if signals.observed_as_hook:
        total += weights["observed_as_hook"]
        reasons.append("observed_as_hook")
    if signals.references_pool_manager:
        total += weights["references_pool_manager"]
        reasons.append("references_pool_manager")
    if signals.hook_callbacks_present >= weights["hook_interface_min_callbacks"]:
        total += weights["implements_hook_interface"]
        reasons.append(f"implements_hook_interface({signals.hook_callbacks_present}/10)")
    if signals.launchpad_selector_hits:
        points = min(
            weights["launchpad_selector"] * len(signals.launchpad_selector_hits),
            weights["launchpad_selector_cap"],
        )
        total += points
        reasons.append(f"launchpad_selectors({len(signals.launchpad_selector_hits)})")
    if not signals.permissions_consistent:
        total += weights["permissions_inconsistent"]
        reasons.append("permissions_inconsistent")

    return max(total, 0), tuple(reasons)


def classify(code: bytes, address: str, *, observed_as_hook: bool, config: Config) -> Verdict:
    signals = extract_signals(
        code,
        address,
        observed_as_hook=observed_as_hook,
        pool_manager=config.pool_manager,
        launchpad_selectors=config.launchpad_selectors,
    )
    if not code:
        return Verdict(signals.identity, Label.IGNORE, 0, signals, ())

    total, reasons = score_signals(signals, config.score_weights)
    if total >= config.launchpad_threshold:
        label = Label.LAUNCHPAD
    elif total >= config.candidate_threshold:
        label = Label.CANDIDATE
    else:
        label = Label.IGNORE
    return Verdict(signals.identity, label, total, signals, reasons)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/classifier/ -v`
Expected: all pass. The classifier package is now complete and has never touched the network.

- [ ] **Step 5: Commit**

```bash
git add src/scanner/classifier/score.py tests/classifier/test_score.py
git commit -m "feat: signal extraction and launchpad scoring"
```

---

### Task 7: Async JSON-RPC client

**Files:**
- Create: `src/scanner/rpc/__init__.py`, `src/scanner/rpc/client.py`
- Test: `tests/rpc/test_client.py`

**Interfaces:**
- Consumes: nothing from earlier tasks
- Produces: `RpcError` (exception with `.code: int`, `.message: str`), `JsonRpcClient(url, *, max_rps=2.0, timeout=60.0, max_retries=5)` with `async call(method: str, params: list) -> Any`, `async block_number() -> int`, `async get_code(address: str) -> bytes`, `async aclose()`, and async-context-manager support

- [ ] **Step 1: Write the failing test**

`tests/rpc/test_client.py`:
```python
import httpx
import pytest

from scanner.rpc.client import JsonRpcClient, RpcError


def make_client(handler, **kwargs):
    transport = httpx.MockTransport(handler)
    return JsonRpcClient("https://rpc.example", transport=transport, max_rps=1000.0, **kwargs)


async def test_call_returns_result():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x2a"})

    async with make_client(handler) as client:
        assert await client.call("eth_blockNumber", []) == "0x2a"


async def test_block_number_decodes_hex():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x1ecb71e"})

    async with make_client(handler) as client:
        assert await client.block_number() == 32290590


async def test_get_code_returns_bytes():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x6080"})

    async with make_client(handler) as client:
        assert await client.get_code("0x" + "11" * 20) == bytes([0x60, 0x80])


async def test_get_code_handles_empty_account():
    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "0x"})

    async with make_client(handler) as client:
        assert await client.get_code("0x" + "11" * 20) == b""


async def test_json_rpc_error_raises_rpc_error_with_code():
    def handler(request):
        return httpx.Response(
            200,
            json={"jsonrpc": "2.0", "id": 1,
                  "error": {"code": -32615, "message": "eth_getLogs is limited to a 5 range"}},
        )

    async with make_client(handler) as client:
        with pytest.raises(RpcError) as excinfo:
            await client.call("eth_getLogs", [{}])
        assert excinfo.value.code == -32615
        assert "5 range" in excinfo.value.message


async def test_retries_on_429_then_succeeds():
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(429)
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    async with make_client(handler, backoff_base=0.0) as client:
        assert await client.call("eth_blockNumber", []) == "ok"
    assert calls["n"] == 3


async def test_gives_up_after_max_retries():
    def handler(request):
        return httpx.Response(429)

    async with make_client(handler, backoff_base=0.0, max_retries=2) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await client.call("eth_blockNumber", [])


async def test_413_raises_immediately_without_retrying():
    """413 is a provider plan limit, not congestion. Retrying wastes budget."""
    calls = {"n": 0}

    def handler(request):
        calls["n"] += 1
        return httpx.Response(413, json={
            "jsonrpc": "2.0", "id": 1,
            "error": {"code": -32615, "message": "eth_getLogs is limited to a 5 range"}})

    async with make_client(handler, backoff_base=0.0) as client:
        with pytest.raises(RpcError):
            await client.call("eth_getLogs", [{}])
    assert calls["n"] == 1


async def test_sends_a_non_default_user_agent():
    """The public endpoint returns 403 for urllib's default agent."""
    seen = {}

    def handler(request):
        seen["ua"] = request.headers.get("user-agent", "")
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    async with make_client(handler) as client:
        await client.call("eth_blockNumber", [])
    assert seen["ua"]
    assert "python-httpx" not in seen["ua"].lower()


async def test_rate_limiter_spaces_out_requests():
    import time

    def handler(request):
        return httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": "ok"})

    transport = httpx.MockTransport(handler)
    async with JsonRpcClient("https://rpc.example", transport=transport, max_rps=20.0) as client:
        start = time.monotonic()
        for _ in range(3):
            await client.call("eth_blockNumber", [])
        elapsed = time.monotonic() - start
    assert elapsed >= 0.10  # two gaps of at least 1/20s
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/rpc/test_client.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.rpc'`

- [ ] **Step 3: Implement `src/scanner/rpc/client.py`**

```python
"""Async JSON-RPC client with rate limiting and retry.

Both endpoints have quirks that are handled here rather than at call sites:
the public RPC returns 403 for a default User-Agent and 429s above roughly
2-5 req/s; QuickNode returns 413 with code -32615 for plan limits, which is
permanent and must not be retried.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Self

import httpx

USER_AGENT = "scanner/0.1"
_PERMANENT_STATUS = frozenset({413})
_RETRY_STATUS = frozenset({429, 500, 502, 503, 504})


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message


class JsonRpcClient:
    def __init__(
        self,
        url: str,
        *,
        max_rps: float = 2.0,
        timeout: float = 60.0,
        max_retries: int = 5,
        backoff_base: float = 0.5,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if max_retries < 1:
            raise ValueError(
                f"max_retries must be at least 1 (got {max_retries}); "
                "one attempt is always made"
            )
        self._url = url
        self._min_interval = 1.0 / max_rps if max_rps > 0 else 0.0
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._last_request = 0.0
        self._lock = asyncio.Lock()
        self._client = httpx.AsyncClient(
            timeout=timeout,
            transport=transport,
            headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _throttle(self) -> None:
        async with self._lock:
            gap = time.monotonic() - self._last_request
            if gap < self._min_interval:
                await asyncio.sleep(self._min_interval - gap)
            self._last_request = time.monotonic()

    async def call(self, method: str, params: list[Any]) -> Any:
        payload = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
        last_error: Exception | None = None

        for attempt in range(self._max_retries):
            await self._throttle()
            try:
                response = await self._client.post(self._url, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = exc
                await asyncio.sleep(self._backoff_base * (attempt + 1))
                continue

            if response.status_code in _PERMANENT_STATUS:
                self._raise_for_body(response)
                response.raise_for_status()
            if response.status_code in _RETRY_STATUS:
                last_error = httpx.HTTPStatusError(
                    f"{response.status_code} from {method}",
                    request=response.request,
                    response=response,
                )
                await asyncio.sleep(self._backoff_base * (attempt + 1))
                continue

            response.raise_for_status()
            body = response.json()
            if "error" in body:
                error = body["error"]
                raise RpcError(error.get("code", 0), error.get("message", ""))
            return body["result"]

        # Never `assert` here: under `python -O` assertions are stripped, and
        # this function would silently return None from a total failure.
        if last_error is None:
            raise RuntimeError(f"{method} exhausted retries without an error")
        raise last_error

    @staticmethod
    def _raise_for_body(response: httpx.Response) -> None:
        try:
            body = response.json()
        except ValueError:
            return
        if isinstance(body, dict) and "error" in body:
            error = body["error"]
            raise RpcError(error.get("code", 0), error.get("message", ""))

    async def block_number(self) -> int:
        return int(await self.call("eth_blockNumber", []), 16)

    async def get_code(self, address: str) -> bytes:
        result: str = await self.call("eth_getCode", [address, "latest"])
        return bytes.fromhex(result.removeprefix("0x"))
```

Create `src/scanner/rpc/__init__.py` as an empty file.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/rpc/test_client.py -v`
Expected: 10 passed

- [ ] **Step 5: Commit**

```bash
git add src/scanner/rpc/ tests/rpc/
git commit -m "feat: async JSON-RPC client with rate limiting and retry"
```

---

### Task 8: Adaptive `eth_getLogs` pagination

The public RPC accepts any block range but caps results at 10,000 logs per query. History holds roughly 270,000 `Initialize` events, so ranges must split adaptively on the cap rather than using a fixed window.

**Files:**
- Create: `src/scanner/rpc/logs.py`
- Test: `tests/rpc/test_logs.py`

**Interfaces:**
- Consumes: `JsonRpcClient`, `RpcError`
- Produces: `is_range_error(exc: RpcError) -> bool`, `async iter_logs(client, *, address, topics, from_block, to_block, initial_span=100_000) -> AsyncIterator[tuple[int, int, list[dict]]]` yielding `(chunk_from, chunk_to, logs)` in ascending block order

- [ ] **Step 1: Write the failing test**

`tests/rpc/test_logs.py`:
```python
import pytest

from scanner.rpc.client import RpcError
from scanner.rpc.logs import is_range_error, iter_logs


class FakeClient:
    """Serves logs from a dict of block -> count, enforcing a result cap the
    way the public RPC does."""

    def __init__(self, per_block: dict[int, int], cap: int = 10_000):
        self.per_block = per_block
        self.cap = cap
        self.calls: list[tuple[int, int]] = []

    async def call(self, method, params):
        flt = params[0]
        lo = int(flt["fromBlock"], 16)
        hi = int(flt["toBlock"], 16)
        self.calls.append((lo, hi))
        total = sum(n for b, n in self.per_block.items() if lo <= b <= hi)
        if total > self.cap:
            raise RpcError(-32000, f"logs matched by query exceeds limit of {self.cap}")
        return [
            {"blockNumber": hex(b), "logIndex": hex(i)}
            for b, n in sorted(self.per_block.items())
            if lo <= b <= hi
            for i in range(n)
        ]


def test_is_range_error_detects_public_rpc_result_cap():
    assert is_range_error(RpcError(-32000, "logs matched by query exceeds limit of 10000"))


def test_is_range_error_detects_quicknode_block_range_cap():
    assert is_range_error(RpcError(-32615, "eth_getLogs is limited to a 5 range, upgrade"))


def test_is_range_error_ignores_unrelated_errors():
    assert not is_range_error(RpcError(-32000, "header not found"))


async def test_yields_all_logs_when_under_the_cap():
    client = FakeClient({10: 3, 20: 2})
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=100)]
    assert sum(len(logs) for _, _, logs in chunks) == 5


async def test_splits_range_when_cap_is_exceeded():
    # 12,000 logs in one block range forces a split.
    client = FakeClient({10: 6_000, 90: 6_000}, cap=10_000)
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=100)]
    assert sum(len(logs) for _, _, logs in chunks) == 12_000
    assert len(client.calls) > 1


async def test_chunks_are_yielded_in_ascending_block_order():
    client = FakeClient({b: 400 for b in range(0, 100, 5)}, cap=1_000)
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=99, initial_span=100)]
    starts = [lo for lo, _, _ in chunks]
    assert starts == sorted(starts)


async def test_covers_every_block_exactly_once():
    client = FakeClient({b: 300 for b in range(0, 50)}, cap=1_000)
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=0, to_block=49, initial_span=50)]
    covered = []
    for lo, hi, _ in chunks:
        covered.extend(range(lo, hi + 1))
    assert covered == list(range(0, 50))


async def test_single_block_over_cap_raises_rather_than_looping_forever():
    client = FakeClient({7: 20_000}, cap=10_000)
    with pytest.raises(RpcError):
        [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                    from_block=7, to_block=7)]


async def test_empty_range_yields_nothing():
    client = FakeClient({})
    chunks = [c async for c in iter_logs(client, address="0xpm", topics=["0xt"],
                                         from_block=10, to_block=5)]
    assert chunks == []
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/rpc/test_logs.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.rpc.logs'`

- [ ] **Step 3: Implement `src/scanner/rpc/logs.py`**

```python
"""Adaptive eth_getLogs pagination.

Endpoints cap differently: the public RPC allows any block range but caps
results at 10,000 per query; QuickNode's Discover tier caps the block range at
5. Both surface as an error that means "ask for less", so both trigger a split.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any, Protocol

from scanner.rpc.client import RpcError

_RANGE_ERROR_MARKERS = ("exceeds limit", "limited to a", "range is too large", "query returned more")


class SupportsCall(Protocol):
    async def call(self, method: str, params: list[Any]) -> Any: ...


def is_range_error(exc: RpcError) -> bool:
    """True when the provider is saying 'ask for a smaller range'."""
    message = exc.message.lower()
    return any(marker in message for marker in _RANGE_ERROR_MARKERS)


async def iter_logs(
    client: SupportsCall,
    *,
    address: str,
    topics: list[str],
    from_block: int,
    to_block: int,
    initial_span: int = 100_000,
) -> AsyncIterator[tuple[int, int, list[dict]]]:
    """Yield (chunk_from, chunk_to, logs) in ascending block order, splitting
    any window the provider refuses. Every block in range is covered once."""
    if initial_span < 1:
        raise ValueError(f"initial_span must be at least 1 (got {initial_span})")
    lo = from_block
    span = initial_span

    while lo <= to_block:
        hi = min(lo + span - 1, to_block)
        try:
            logs = await client.call(
                "eth_getLogs",
                [{"address": address, "topics": topics,
                  "fromBlock": hex(lo), "toBlock": hex(hi)}],
            )
        except RpcError as exc:
            if not is_range_error(exc):
                raise
            if hi == lo:
                # A single block exceeds the cap; splitting cannot help.
                raise
            span = max((hi - lo + 1) // 2, 1)
            continue

        yield lo, hi, logs
        lo = hi + 1
        # Grow back gently so one dense window does not pin the span low.
        # The floor of 1 is load-bearing: a span <= 0 makes hi < lo, which a
        # provider answers with an empty result, leaving lo unchanged forever.
        span = max(min(span * 2, initial_span), 1)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/rpc/test_logs.py -v`
Expected: 9 passed

- [ ] **Step 5: Commit**

```bash
git add src/scanner/rpc/logs.py tests/rpc/test_logs.py
git commit -m "feat: adaptive eth_getLogs pagination that splits on provider caps"
```

---

### Task 9: SQLite store

**Files:**
- Create: `src/scanner/store.py`
- Test: `tests/test_store.py`

**Interfaces:**
- Consumes: `Identity`, `Label`, `Verdict`
- Produces: `Store(db_path: Path)` with `create_schema()`, `record_pool(pool_id, hook, currency0, currency1, block_number)`, `record_contract(address, identity, block_number)`, `record_verdict(verdict)`, `known_contract(address) -> bool`, `verdict_for(identity) -> tuple[Label, int] | None`, `get_cursor(name) -> int`, `set_cursor(name, block_number)`, `top_hooks_by_pool_count(limit) -> list[tuple[str, int]]`, `identity_stats() -> dict[str, int]`, `close()`

- [ ] **Step 1: Write the failing test**

`tests/test_store.py`:
```python
import pytest

from scanner.classifier.score import Label
from scanner.classifier.skeleton import Identity
from scanner.store import Store

IDENT = Identity(length=10289, digest="66ec05e1cc0db80a5ee0")
OTHER = Identity(length=6660, digest="5093b1e0e624e05956e4")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "test.db")
    s.create_schema()
    yield s
    s.close()


def test_create_schema_is_idempotent(tmp_path):
    s = Store(tmp_path / "t.db")
    s.create_schema()
    s.create_schema()
    s.close()


def test_cursor_defaults_to_zero(store):
    assert store.get_cursor("backfill") == 0


def test_cursor_round_trips(store):
    store.set_cursor("backfill", 12345)
    assert store.get_cursor("backfill") == 12345


def test_cursor_overwrites_rather_than_duplicating(store):
    store.set_cursor("backfill", 1)
    store.set_cursor("backfill", 2)
    assert store.get_cursor("backfill") == 2


def test_record_and_detect_known_contract(store):
    assert not store.known_contract("0xabc")
    store.record_contract("0xabc", IDENT, 100)
    assert store.known_contract("0xabc")


def test_recording_the_same_contract_twice_is_safe(store):
    store.record_contract("0xabc", IDENT, 100)
    store.record_contract("0xabc", IDENT, 200)
    assert store.known_contract("0xabc")


def test_two_addresses_can_share_one_identity(store):
    """The core behaviour: per-token hooks are many addresses, one launchpad."""
    store.record_contract("0xaaa", IDENT, 100)
    store.record_contract("0xbbb", IDENT, 101)
    stats = store.identity_stats()
    assert stats["contracts"] == 2
    assert stats["identities"] == 1


def test_pools_are_recorded_and_counted_per_hook(store):
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    store.record_pool("0xpool2", "0xhook", "0xc0", "0xc2", 11)
    store.record_pool("0xpool3", "0xother", "0xc0", "0xc3", 12)
    assert store.top_hooks_by_pool_count(limit=2) == [("0xhook", 2), ("0xother", 1)]


def test_recording_the_same_pool_twice_does_not_double_count(store):
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    store.record_pool("0xpool1", "0xhook", "0xc0", "0xc1", 10)
    assert store.top_hooks_by_pool_count(limit=1) == [("0xhook", 1)]


def test_verdict_round_trips(store):
    from scanner.classifier.score import Signals, Verdict
    from scanner.classifier.hookflags import HookFlag

    signals = Signals(
        identity=IDENT, permissions=HookFlag(0x2AEC), bonding_curve=True,
        hook_callbacks_present=10, permissions_consistent=True,
        references_pool_manager=True, launchpad_selector_hits=frozenset(),
        observed_as_hook=True,
    )
    store.record_verdict(Verdict(IDENT, Label.LAUNCHPAD, 110, signals, ("bonding_curve",)))
    assert store.verdict_for(IDENT) == (Label.LAUNCHPAD, 110)


def test_verdict_for_unknown_identity_is_none(store):
    assert store.verdict_for(OTHER) is None


def test_label_for_address_joins_contract_to_identity(store):
    from scanner.classifier.hookflags import HookFlag
    from scanner.classifier.score import Signals, Verdict

    signals = Signals(
        identity=IDENT, permissions=HookFlag(0x2AEC), bonding_curve=True,
        hook_callbacks_present=10, permissions_consistent=True,
        references_pool_manager=True, launchpad_selector_hits=frozenset(),
        observed_as_hook=True,
    )
    store.record_contract("0xABC", IDENT, 100)
    store.record_verdict(Verdict(IDENT, Label.LAUNCHPAD, 110, signals, ()))
    assert store.label_for_address("0xabc") == "LAUNCHPAD"
    assert store.label_for_address("0xnothere") is None


def test_label_counts_groups_identities(store):
    from scanner.classifier.hookflags import HookFlag
    from scanner.classifier.score import Signals, Verdict

    def verdict(ident, label):
        signals = Signals(
            identity=ident, permissions=HookFlag(0), bonding_curve=False,
            hook_callbacks_present=0, permissions_consistent=True,
            references_pool_manager=False, launchpad_selector_hits=frozenset(),
            observed_as_hook=False,
        )
        return Verdict(ident, label, 0, signals, ())

    store.record_verdict(verdict(IDENT, Label.LAUNCHPAD))
    store.record_verdict(verdict(OTHER, Label.IGNORE))
    assert store.label_counts() == {"LAUNCHPAD": 1, "IGNORE": 1}
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_store.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.store'`

- [ ] **Step 3: Implement `src/scanner/store.py`**

```python
"""SQLite persistence.

Identity is (length, digest), so many contract addresses collapse onto one
launchpad identity — the point of skeleton normalization.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from scanner.classifier.score import Label, Verdict
from scanner.classifier.skeleton import Identity

SCHEMA = """
CREATE TABLE IF NOT EXISTS identities (
    length      INTEGER NOT NULL,
    digest      TEXT    NOT NULL,
    label       TEXT    NOT NULL,
    score       INTEGER NOT NULL,
    permissions INTEGER NOT NULL DEFAULT 0,
    bonding_curve INTEGER NOT NULL DEFAULT 0,
    reasons     TEXT    NOT NULL DEFAULT '',
    PRIMARY KEY (length, digest)
);

CREATE TABLE IF NOT EXISTS contracts (
    address          TEXT    PRIMARY KEY,
    length           INTEGER NOT NULL,
    digest           TEXT    NOT NULL,
    first_seen_block INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_contracts_identity ON contracts (length, digest);

CREATE TABLE IF NOT EXISTS pools (
    pool_id      TEXT    PRIMARY KEY,
    hook         TEXT    NOT NULL,
    currency0    TEXT    NOT NULL,
    currency1    TEXT    NOT NULL,
    block_number INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pools_hook ON pools (hook);

CREATE TABLE IF NOT EXISTS cursors (
    name         TEXT    PRIMARY KEY,
    block_number INTEGER NOT NULL
);
"""


class Store:
    def __init__(self, db_path: Path) -> None:
        self._conn = sqlite3.connect(db_path)
        self._conn.execute("PRAGMA journal_mode=WAL")

    def create_schema(self) -> None:
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def commit(self) -> None:
        self._conn.commit()

    # --- cursors ---------------------------------------------------------

    def get_cursor(self, name: str) -> int:
        row = self._conn.execute(
            "SELECT block_number FROM cursors WHERE name = ?", (name,)
        ).fetchone()
        return row[0] if row else 0

    def set_cursor(self, name: str, block_number: int) -> None:
        self._conn.execute(
            "INSERT INTO cursors (name, block_number) VALUES (?, ?) "
            "ON CONFLICT(name) DO UPDATE SET block_number = excluded.block_number",
            (name, block_number),
        )
        self._conn.commit()

    # --- contracts and identities ---------------------------------------

    def known_contract(self, address: str) -> bool:
        return (
            self._conn.execute(
                "SELECT 1 FROM contracts WHERE address = ?", (address.lower(),)
            ).fetchone()
            is not None
        )

    def record_contract(self, address: str, identity: Identity, block_number: int) -> None:
        self._conn.execute(
            "INSERT INTO contracts (address, length, digest, first_seen_block) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(address) DO NOTHING",
            (address.lower(), identity.length, identity.digest, block_number),
        )

    def record_verdict(self, verdict: Verdict) -> None:
        self._conn.execute(
            "INSERT INTO identities (length, digest, label, score, permissions, "
            "bonding_curve, reasons) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(length, digest) DO UPDATE SET "
            "label = excluded.label, score = excluded.score, reasons = excluded.reasons, "
            "permissions = excluded.permissions, bonding_curve = excluded.bonding_curve",
            (
                verdict.identity.length,
                verdict.identity.digest,
                str(verdict.label),
                verdict.score,
                int(verdict.signals.permissions),
                int(verdict.signals.bonding_curve),
                ",".join(verdict.reasons),
            ),
        )

    def verdict_for(self, identity: Identity) -> tuple[Label, int] | None:
        row = self._conn.execute(
            "SELECT label, score FROM identities WHERE length = ? AND digest = ?",
            (identity.length, identity.digest),
        ).fetchone()
        return (Label(row[0]), row[1]) if row else None

    # --- pools -----------------------------------------------------------

    def record_pool(
        self, pool_id: str, hook: str, currency0: str, currency1: str, block_number: int
    ) -> None:
        self._conn.execute(
            "INSERT INTO pools (pool_id, hook, currency0, currency1, block_number) "
            "VALUES (?, ?, ?, ?, ?) ON CONFLICT(pool_id) DO NOTHING",
            (pool_id.lower(), hook.lower(), currency0.lower(), currency1.lower(), block_number),
        )

    def top_hooks_by_pool_count(self, limit: int) -> list[tuple[str, int]]:
        return [
            (row[0], row[1])
            for row in self._conn.execute(
                "SELECT hook, COUNT(*) AS n FROM pools "
                "WHERE hook != ? GROUP BY hook ORDER BY n DESC, hook ASC LIMIT ?",
                ("0x" + "00" * 20, limit),
            )
        ]

    def label_for_address(self, address: str) -> str | None:
        row = self._conn.execute(
            "SELECT i.label FROM contracts c "
            "JOIN identities i ON i.length = c.length AND i.digest = c.digest "
            "WHERE c.address = ?",
            (address.lower(),),
        ).fetchone()
        return row[0] if row else None

    def label_counts(self) -> dict[str, int]:
        return {
            row[0]: row[1]
            for row in self._conn.execute(
                "SELECT label, COUNT(*) FROM identities GROUP BY label"
            )
        }

    def identity_stats(self) -> dict[str, int]:
        contracts = self._conn.execute("SELECT COUNT(*) FROM contracts").fetchone()[0]
        identities = self._conn.execute(
            "SELECT COUNT(*) FROM (SELECT DISTINCT length, digest FROM contracts)"
        ).fetchone()[0]
        pools = self._conn.execute("SELECT COUNT(*) FROM pools").fetchone()[0]
        return {"contracts": contracts, "identities": identities, "pools": pools}
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/test_store.py -v`
Expected: 13 passed

- [ ] **Step 5: Commit**

```bash
git add src/scanner/store.py tests/test_store.py
git commit -m "feat: SQLite store keyed on normalized identity"
```

---

### Task 10: `Initialize` log parsing and the backfill pipeline

**Files:**
- Create: `src/scanner/sources/__init__.py`, `src/scanner/sources/backfill.py`
- Test: `tests/sources/test_backfill.py`

**Interfaces:**
- Consumes: `iter_logs`, `JsonRpcClient`, `Store`, `classify`, `Config`
- Produces: `InitializeEvent` (frozen dataclass: `pool_id: str`, `currency0: str`, `currency1: str`, `fee: int`, `tick_spacing: int`, `hooks: str`, `block_number: int`), `parse_initialize(log: dict) -> InitializeEvent`, `async run_backfill(*, logs_client, code_client, store, config, head, progress=None) -> dict[str, int]`

- [ ] **Step 1: Write the failing test**

`tests/sources/test_backfill.py`:
```python
import pytest

from scanner.classifier.score import Label
from scanner.classifier.skeleton import identity
from scanner.config import Config
from scanner.sources.backfill import InitializeEvent, parse_initialize, run_backfill
from scanner.store import Store

ZERO = "0x" + "00" * 20
CURVE_HOOK = "0x75a54357d9c78a2db19004a5fdc76c50f9242aec"


def make_log(pool_id, currency0, currency1, hooks, block_number, fee=3000, tick_spacing=60):
    """Build an Initialize log the way PoolManager emits it: three indexed
    topics, then five 32-byte data words."""
    def word(value: int) -> str:
        return f"{value & (2**256 - 1):064x}"

    data = (
        word(fee)
        + word(tick_spacing)
        + word(int(hooks, 16))
        + word(0)  # sqrtPriceX96
        + word(0)  # tick
    )
    return {
        "topics": [
            "0xdd466e674ea557f56295e2d0218a125ea4b4f0f6f3307b95f85e6110838d6438",
            pool_id,
            "0x" + "00" * 12 + currency0.removeprefix("0x"),
            "0x" + "00" * 12 + currency1.removeprefix("0x"),
        ],
        "data": "0x" + data,
        "blockNumber": hex(block_number),
    }


def test_parse_initialize_extracts_all_fields():
    log = make_log("0x" + "ab" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 500)
    event = parse_initialize(log)
    assert event == InitializeEvent(
        pool_id="0x" + "ab" * 32,
        currency0=ZERO,
        currency1="0x" + "11" * 20,
        fee=3000,
        tick_spacing=60,
        hooks=CURVE_HOOK,
        block_number=500,
    )


def test_parse_initialize_handles_hookless_pool():
    log = make_log("0x" + "cd" * 32, ZERO, "0x" + "11" * 20, ZERO, 7)
    assert parse_initialize(log).hooks == ZERO


def test_parse_initialize_handles_negative_tick_spacing():
    # int24 is two's complement; -60 must not decode as a huge positive.
    log = make_log("0x" + "ef" * 32, ZERO, "0x" + "11" * 20, ZERO, 9, tick_spacing=-60)
    assert parse_initialize(log).tick_spacing == -60


class FakeLogsClient:
    def __init__(self, logs):
        self._logs = logs

    async def call(self, method, params):
        flt = params[0]
        lo, hi = int(flt["fromBlock"], 16), int(flt["toBlock"], 16)
        return [log for log in self._logs if lo <= int(log["blockNumber"], 16) <= hi]


class FakeCodeClient:
    def __init__(self, code_by_address):
        self._code = {a.lower(): c for a, c in code_by_address.items()}
        self.calls = 0

    async def get_code(self, address):
        self.calls += 1
        return self._code.get(address.lower(), b"")


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    return Config.load(db_path=tmp_path / "s.db")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "backfill.db")
    s.create_schema()
    yield s
    s.close()


async def test_backfill_records_pools_and_classifies_hooks(store, config, hook_code):
    logs = [make_log("0x" + "01" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 10)]
    stats = await run_backfill(
        logs_client=FakeLogsClient(logs),
        code_client=FakeCodeClient({CURVE_HOOK: hook_code["curve_hook"]}),
        store=store, config=config, head=100,
    )
    assert stats["pools"] == 1
    assert stats["contracts"] == 1
    assert store.top_hooks_by_pool_count(limit=1) == [(CURVE_HOOK.lower(), 1)]
    label, _ = store.verdict_for(identity(hook_code["curve_hook"]))
    assert label is Label.LAUNCHPAD


async def test_backfill_skips_the_zero_hook(store, config):
    logs = [make_log("0x" + "02" * 32, ZERO, "0x" + "11" * 20, ZERO, 10)]
    code_client = FakeCodeClient({})
    stats = await run_backfill(
        logs_client=FakeLogsClient(logs), code_client=code_client,
        store=store, config=config, head=100,
    )
    assert stats["pools"] == 1
    assert code_client.calls == 0  # never fetch code for a hookless pool


async def test_backfill_fetches_each_address_only_once(store, config, hook_code):
    logs = [
        make_log("0x" + "03" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 10),
        make_log("0x" + "04" * 32, ZERO, "0x" + "22" * 20, CURVE_HOOK, 11),
    ]
    code_client = FakeCodeClient({CURVE_HOOK: hook_code["curve_hook"]})
    await run_backfill(logs_client=FakeLogsClient(logs), code_client=code_client,
                       store=store, config=config, head=100)
    assert code_client.calls == 1


async def test_backfill_advances_the_cursor(store, config):
    await run_backfill(logs_client=FakeLogsClient([]), code_client=FakeCodeClient({}),
                       store=store, config=config, head=250)
    assert store.get_cursor("backfill") == 250


async def test_backfill_resumes_from_the_cursor(store, config, hook_code):
    store.set_cursor("backfill", 50)
    logs = [make_log("0x" + "05" * 32, ZERO, "0x" + "11" * 20, CURVE_HOOK, 10)]
    stats = await run_backfill(
        logs_client=FakeLogsClient(logs),
        code_client=FakeCodeClient({CURVE_HOOK: hook_code["curve_hook"]}),
        store=store, config=config, head=100,
    )
    assert stats["pools"] == 0  # the block-10 log is behind the cursor


async def test_backfill_collapses_two_addresses_onto_one_identity(store, config, hook_code):
    """Per-token hooks: distinct addresses, same launchpad."""
    addr_a = "0x441f773b3bb1ed4c6457d0528624112e43c02acc"
    addr_b = "0x778b0c4eea7d35d66513b587ba87fc9084b0eacc"
    logs = [
        make_log("0x" + "06" * 32, ZERO, "0x" + "11" * 20, addr_a, 10),
        make_log("0x" + "07" * 32, ZERO, "0x" + "22" * 20, addr_b, 11),
    ]
    await run_backfill(
        logs_client=FakeLogsClient(logs),
        code_client=FakeCodeClient({addr_a: hook_code["pair_a"], addr_b: hook_code["pair_b"]}),
        store=store, config=config, head=100,
    )
    stats = store.identity_stats()
    assert stats["contracts"] == 2
    assert stats["identities"] == 1
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/sources/test_backfill.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.sources'`

- [ ] **Step 3: Implement `src/scanner/sources/backfill.py`**

```python
"""Log-driven backfill.

Scanning every block is not viable: 32.34M blocks at 100ms. PoolManager's
Initialize event carries poolId, both currencies, and the hook address, so one
paginated log scan reconstructs every pool and every hook that has ever
existed. Roughly 270k events across history.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from scanner.classifier.score import classify
from scanner.classifier.skeleton import identity
from scanner.config import Config
from scanner.rpc.logs import iter_logs
from scanner.store import Store

ZERO_ADDRESS = "0x" + "00" * 20
_CURSOR = "backfill"
_WORD = 64  # hex chars per 32-byte word
_INT24_SIGN_BIT = 1 << 23
_INT24_RANGE = 1 << 24


class SupportsGetCode(Protocol):
    async def get_code(self, address: str) -> bytes: ...


@dataclass(frozen=True)
class InitializeEvent:
    pool_id: str
    currency0: str
    currency1: str
    fee: int
    tick_spacing: int
    hooks: str
    block_number: int


def _word(data: str, index: int) -> str:
    return data[index * _WORD : (index + 1) * _WORD]


def _as_address(word: str) -> str:
    return "0x" + word[-40:]


def _as_int24(word: str) -> int:
    value = int(word, 16) % _INT24_RANGE
    return value - _INT24_RANGE if value & _INT24_SIGN_BIT else value


def parse_initialize(log: dict[str, Any]) -> InitializeEvent:
    """Decode PoolManager's Initialize: three indexed topics (poolId,
    currency0, currency1) then five data words (fee, tickSpacing, hooks,
    sqrtPriceX96, tick)."""
    data = log["data"].removeprefix("0x")
    return InitializeEvent(
        pool_id=log["topics"][1],
        currency0=_as_address(log["topics"][2]),
        currency1=_as_address(log["topics"][3]),
        fee=int(_word(data, 0), 16),
        tick_spacing=_as_int24(_word(data, 1)),
        hooks=_as_address(_word(data, 2)),
        block_number=int(log["blockNumber"], 16),
    )


async def run_backfill(
    *,
    logs_client: Any,
    code_client: SupportsGetCode,
    store: Store,
    config: Config,
    head: int,
    progress: Callable[[int, int, int], None] | None = None,
) -> dict[str, int]:
    """Scan Initialize logs from the stored cursor to `head`, recording pools
    and classifying every distinct hook exactly once. Resumable: the cursor
    advances per chunk, so an interrupted run continues where it stopped."""
    start = store.get_cursor(_CURSOR)
    pools = 0
    contracts = 0

    async for chunk_from, chunk_to, logs in iter_logs(
        logs_client,
        address=config.pool_manager,
        topics=[config.initialize_topic],
        from_block=start,
        to_block=head,
    ):
        for log in logs:
            event = parse_initialize(log)
            store.record_pool(
                event.pool_id, event.hooks, event.currency0, event.currency1,
                event.block_number,
            )
            pools += 1

            if event.hooks == ZERO_ADDRESS or store.known_contract(event.hooks):
                continue

            code = await code_client.get_code(event.hooks)
            ident = identity(code)
            store.record_contract(event.hooks, ident, event.block_number)
            store.record_verdict(
                classify(code, event.hooks, observed_as_hook=True, config=config)
            )
            contracts += 1

        store.commit()
        store.set_cursor(_CURSOR, chunk_to)
        if progress is not None:
            progress(chunk_to, pools, contracts)

    store.set_cursor(_CURSOR, head)
    return {"pools": pools, "contracts": contracts}
```

Create `src/scanner/sources/__init__.py` as an empty file.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest tests/sources/test_backfill.py -v`
Expected: 9 passed

- [ ] **Step 5: Commit**

```bash
git add src/scanner/sources/ tests/sources/
git commit -m "feat: Initialize log parsing and resumable backfill pipeline"
```

---

### Task 11: CLI and the calibration gate

**This task decides whether the design survives.** The backfill produces a labelled corpus for free: hooks with the most pools are known-good launchpads by construction. If the classifier does not recover the top 10, it is wrong, and Phases 3–5 must not be built on it.

**Files:**
- Create: `src/scanner/cli.py`, `src/scanner/__main__.py`, `src/scanner/calibrate.py`
- Test: `tests/test_calibrate.py`

**Interfaces:**
- Consumes: everything above
- Produces: `CalibrationReport` (frozen dataclass: `top_hooks`, `recovered`, `missed`, `identity_count`, `contract_count`, `pool_count`, `label_counts`), `build_report(store, config, limit=10) -> CalibrationReport`, `report_passes(report) -> bool`, `format_report(report) -> str`

- [ ] **Step 1: Write the failing test**

`tests/test_calibrate.py`:
```python
import pytest

from scanner.calibrate import build_report, report_passes
from scanner.classifier.score import Label, classify
from scanner.classifier.skeleton import identity
from scanner.config import Config
from scanner.store import Store

CURVE_HOOK = "0x75a54357d9c78a2db19004a5fdc76c50f9242aec"
FEE_HOOK = "0x4e3468951d49f2eea976ed0d6e75ffcb44a9a544"


@pytest.fixture
def config(tmp_path, monkeypatch):
    monkeypatch.setenv("PUBLIC_RPC", "https://public.example")
    monkeypatch.setenv("QUICKNODE_HTTPS", "https://paid.example")
    return Config.load(db_path=tmp_path / "s.db")


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "cal.db")
    s.create_schema()
    yield s
    s.close()


def seed(store, config, hook_code, address, fixture, pool_count):
    code = hook_code[fixture]
    store.record_contract(address, identity(code), 1)
    store.record_verdict(classify(code, address, observed_as_hook=True, config=config))
    for i in range(pool_count):
        store.record_pool(f"0x{i:064x}{address[-4:]}", address, "0x0", "0x1", 1 + i)
    store.commit()


def test_report_lists_top_hooks_by_pool_count(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 5)
    seed(store, config, hook_code, FEE_HOOK, "fee_hook", 3)
    report = build_report(store, config, limit=10)
    assert [h for h, _ in report.top_hooks] == [CURVE_HOOK.lower(), FEE_HOOK.lower()]


def test_gate_passes_when_all_top_hooks_are_recovered(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 5)
    report = build_report(store, config, limit=10)
    assert report.missed == []
    assert report_passes(report)


def test_gate_fails_when_a_top_hook_is_not_classified(store, config, hook_code):
    # A hook with pools but no verdict recorded — exactly the failure the gate exists to catch.
    for i in range(4):
        store.record_pool(f"0x{i:064x}dead", "0xdeadbeef", "0x0", "0x1", i)
    store.commit()
    report = build_report(store, config, limit=10)
    assert "0xdeadbeef" in report.missed
    assert not report_passes(report)


def test_gate_fails_on_an_empty_corpus(store, config):
    """No pools means backfill did not run. Never report success."""
    report = build_report(store, config, limit=10)
    assert not report_passes(report)


def test_report_counts_identities_and_contracts(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 2)
    seed(store, config, hook_code, FEE_HOOK, "fee_hook", 1)
    report = build_report(store, config, limit=10)
    assert report.contract_count == 2
    assert report.identity_count == 2


def test_report_summarizes_labels(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 2)
    report = build_report(store, config, limit=10)
    assert report.label_counts.get(str(Label.LAUNCHPAD), 0) >= 1


def test_report_counts_pools(store, config, hook_code):
    seed(store, config, hook_code, CURVE_HOOK, "curve_hook", 4)
    assert build_report(store, config, limit=10).pool_count == 4
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run pytest tests/test_calibrate.py -v`
Expected: FAIL — `ModuleNotFoundError: No module named 'scanner.calibrate'`

- [ ] **Step 3: Implement `src/scanner/calibrate.py`**

```python
"""The Phase 2 gate.

Backfill yields a labelled corpus for free: the hooks with the most pools are
known-good launchpads. If the classifier cannot recover them, it is wrong, and
no live code should be built on it.
"""

from __future__ import annotations

from dataclasses import dataclass

from scanner.classifier.score import Label
from scanner.config import Config
from scanner.store import Store

_ACCEPTED = frozenset({str(Label.LAUNCHPAD), str(Label.CANDIDATE)})


@dataclass(frozen=True)
class CalibrationReport:
    top_hooks: list[tuple[str, int]]
    recovered: list[str]
    missed: list[str]
    identity_count: int
    contract_count: int
    pool_count: int
    label_counts: dict[str, int]


def build_report(store: Store, config: Config, limit: int = 10) -> CalibrationReport:
    top_hooks = store.top_hooks_by_pool_count(limit=limit)
    recovered: list[str] = []
    missed: list[str] = []

    for address, _pools in top_hooks:
        label = store.label_for_address(address)
        if label in _ACCEPTED:
            recovered.append(address)
        else:
            missed.append(address)

    stats = store.identity_stats()
    return CalibrationReport(
        top_hooks=top_hooks,
        recovered=recovered,
        missed=missed,
        identity_count=stats["identities"],
        contract_count=stats["contracts"],
        pool_count=stats["pools"],
        label_counts=store.label_counts(),
    )


def report_passes(report: CalibrationReport) -> bool:
    """Pass only with a non-empty corpus and every top hook recovered."""
    return bool(report.top_hooks) and not report.missed


def format_report(report: CalibrationReport) -> str:
    lines = [
        "=== Phase 2 calibration gate ===",
        f"pools:      {report.pool_count:,}",
        f"contracts:  {report.contract_count:,}",
        f"identities: {report.identity_count:,}",
        "",
        "labels: " + ", ".join(f"{k}={v}" for k, v in sorted(report.label_counts.items())),
        "",
        "top hooks by pool count:",
    ]
    recovered = set(report.recovered)
    for address, pools in report.top_hooks:
        mark = "OK  " if address in recovered else "MISS"
        lines.append(f"  [{mark}] {address}  {pools:,} pools")
    lines.append("")
    lines.append("GATE: " + ("PASS" if report_passes(report) else "FAIL"))
    if report.missed:
        lines.append(f"missed {len(report.missed)} of {len(report.top_hooks)} top hooks")
    return "\n".join(lines)
```

- [ ] **Step 4: Implement `src/scanner/cli.py` and `src/scanner/__main__.py`**

`src/scanner/cli.py`:
```python
"""Command line entry points."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from scanner.calibrate import build_report, format_report, report_passes
from scanner.config import Config
from scanner.rpc.client import JsonRpcClient
from scanner.sources.backfill import run_backfill
from scanner.store import Store


async def _backfill(config: Config) -> int:
    store = Store(config.db_path)
    store.create_schema()

    # Endpoint split is deliberate and measured: the public RPC allows any
    # block range (10k-result cap), QuickNode caps getLogs at 5 blocks.
    logs_client = JsonRpcClient(config.public_rpc, max_rps=2.0)
    code_client = JsonRpcClient(config.quicknode_https, max_rps=25.0)

    def progress(block: int, pools: int, contracts: int) -> None:
        print(f"  block {block:,}  pools={pools:,}  contracts={contracts:,}", flush=True)

    try:
        head = await code_client.block_number()
        print(f"backfilling to head {head:,}")
        stats = await run_backfill(
            logs_client=logs_client, code_client=code_client,
            store=store, config=config, head=head, progress=progress,
        )
        print(f"done: {stats['pools']:,} pools, {stats['contracts']:,} contracts")
    finally:
        await logs_client.aclose()
        await code_client.aclose()
        store.close()
    return 0


def _calibrate(config: Config) -> int:
    store = Store(config.db_path)
    store.create_schema()
    try:
        report = build_report(store, config, limit=10)
        print(format_report(report))
        return 0 if report_passes(report) else 1
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scanner")
    parser.add_argument("--db", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("backfill", help="scan Initialize logs from genesis to head")
    sub.add_parser("calibrate", help="run the Phase 2 gate; exit 1 on failure")

    args = parser.parse_args(argv)
    config = Config.load(db_path=args.db)

    if args.command == "backfill":
        return asyncio.run(_backfill(config))
    return _calibrate(config)


if __name__ == "__main__":
    sys.exit(main())
```

`src/scanner/__main__.py`:
```python
import sys

from scanner.cli import main

sys.exit(main())
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest tests/test_calibrate.py -v`
Expected: 7 passed (including `test_report_counts_pools`)

- [ ] **Step 6: Run the full suite**

Run: `uv run pytest -q`
Expected: all pass, no network access from any test.

- [ ] **Step 7: Commit**

```bash
git add src/scanner/cli.py src/scanner/__main__.py src/scanner/calibrate.py tests/test_calibrate.py
git commit -m "feat: CLI and Phase 2 calibration gate"
```

- [ ] **Step 8: Run the real backfill**

```bash
uv run python -m scanner backfill
```
Expected: progress lines advancing toward block ~32.3M. Roughly 270k pools and a few thousand distinct hook contracts. Runs in minutes, not hours — if it looks like hours, the endpoint split is wrong (check `eth_getLogs` is going to `PUBLIC_RPC`).

- [ ] **Step 9: Run the gate**

```bash
uv run python -m scanner calibrate
echo "exit code: $?"
```
Expected: `GATE: PASS`, exit code 0.

**Expect the gate to pass and precision to be poor.** The starting weights were dry-run against all five fixtures: every one scores 60 or higher and labels LAUNCHPAD, including the non-bonding-curve fee hook, which lands exactly on the threshold at 60. With these weights "is a V4 hook" is effectively the same claim as "is a launchpad", so recall will look perfect and precision will be the real problem. That is the expected starting point, not a bug — the gate proves recall, and the label distribution in the report tells you how much precision work remains. Concretely: if `label_counts` shows nearly every identity as LAUNCHPAD, raise `launchpad_threshold` or lower `observed_as_hook` until the bonding-curve hooks separate from ordinary ones, then re-run `calibrate` (it reads the stored corpus, so it is instant — no re-backfill).

**If the gate fails, stop.** Do not proceed to Phase 3. Record which hooks were missed and why, then adjust weights in `DEFAULT_WEIGHTS` or thresholds in `Config` — both are configuration, so calibration should not require code changes. If recovery needs new *signals* rather than new weights, the classifier design needs revisiting and that is a spec-level conversation.

- [ ] **Step 10: Record the calibration result**

Write the gate output to `docs/superpowers/specs/2026-08-10-calibration-results.md`, including: pool count, contract count, identity count, label distribution, the top-10 table, and the novel-identity rate. These numbers are the inputs to the Phase 3–5 plan — alert volume cannot be estimated without them.

```bash
uv run python -m scanner calibrate > docs/superpowers/specs/2026-08-10-calibration-results.md
git add docs/superpowers/specs/2026-08-10-calibration-results.md
git commit -m "docs: Phase 2 calibration results"
```

---

## What comes after

Phases 3–5 (live provider WS with the mint tripwire and suppression list, sequencer feed decoding, alert sinks) get their own plan, written once calibration supplies real numbers. Two things that plan needs and cannot have yet:

1. **Novel-identity rate**, which sets alert volume.
2. **Calibrated weights and thresholds**, which determine what fires an alert at all.

Provider facts already established for that plan: address-less log subscriptions are permitted on QuickNode WSS at ~1.29 GB/day, and the sequencer feed at `wss://feed.mainnet.chain.robinhood.com` decodes to ~2,900 top-level contract creations/day for ~10.5 GB/day of ingress.
