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
