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
    "hook_interface_min_callbacks": 8,
}


def _require(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise ValueError(
            f"{name} is not set. Copy .env.example to .env and fill it in."
        )
    return value


def resolve_db_path(db_path: Path | str | None) -> Path | str:
    """Normalize a --db/DATABASE_URL value the same way for every entry point."""
    if db_path is None:
        return Path("scanner.db")
    if isinstance(db_path, str) and not db_path.startswith("postgresql://"):
        return Path(db_path)
    return db_path


@dataclass(frozen=True)
class Config:
    public_rpc: str
    quicknode_https: str
    db_path: Path | str
    pool_manager: str = POOL_MANAGER
    initialize_topic: str = INITIALIZE_TOPIC
    launchpad_threshold: int = 60
    candidate_threshold: int = 30
    launchpad_selectors: frozenset[bytes] = frozenset()
    score_weights: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))

    @classmethod
    def load(cls, db_path: Path | str | None = None) -> Config:
        load_dotenv()
        db_path = resolve_db_path(db_path)
        return cls(
            public_rpc=_require("PUBLIC_RPC"),
            quicknode_https=_require("QUICKNODE_HTTPS"),
            db_path=db_path,
        )
