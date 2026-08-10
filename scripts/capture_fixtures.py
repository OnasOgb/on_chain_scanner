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
