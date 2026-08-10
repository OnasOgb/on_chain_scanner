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
