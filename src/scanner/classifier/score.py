"""Signal extraction and scoring. Pure — no I/O.

No signal is individually decisive. Hook permission bits are self-describing
but weak alone on a fresh deploy (21% of random addresses have five or fewer of
the low 14 bits set). Bonding-curve pricing is the strongest single tell.
Weights and thresholds live in Config so calibration does not require a rewrite.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from scanner.classifier.bytecode import (
    IHOOKS_CALLBACKS,
    hook_callbacks_present,
    references,
    selectors,
)
from scanner.classifier.hookflags import CALLBACK_FOR_FLAG, HookFlag, is_bonding_curve, permissions
from scanner.classifier.skeleton import Identity, identity
from scanner.config import Config

_HOOK_INTERFACE_MIN_CALLBACKS = 8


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
    if signals.hook_callbacks_present >= _HOOK_INTERFACE_MIN_CALLBACKS:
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
