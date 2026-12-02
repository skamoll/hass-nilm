"""Summaries and quality thresholds for the reference-meter check."""

from __future__ import annotations

from collections.abc import Iterable
from statistics import median
from typing import TypedDict

from .replay import ReplayReport

MIN_CHECKED_CYCLES = 8
MIN_CONFIRMATION_PCT = 60.0
MEDIAN_DROP_POINTS = 25.0


class CheckCounts(TypedDict):
    cycles: int
    confirmed: int
    not_confirmed: int
    without_reference: int
    flickers: int
    energy_kwh: float
    confirmation_pct: float | None


def _empty_counts() -> CheckCounts:
    return {
        "cycles": 0,
        "confirmed": 0,
        "not_confirmed": 0,
        "without_reference": 0,
        "flickers": 0,
        "energy_kwh": 0.0,
        "confirmation_pct": None,
    }


def confirmation_rate(confirmed: int, not_confirmed: int) -> float | None:
    """Percentage of cycles with a usable reference that were confirmed."""
    checked = confirmed + not_confirmed
    return 100 * confirmed / checked if checked else None


def summarize_reference(
    report: ReplayReport, appliance_ids: Iterable[str]
) -> tuple[dict[str, CheckCounts], CheckCounts]:
    """Summarize every configured appliance and pool counts for the line."""
    appliances = {aid: _empty_counts() for aid in appliance_ids}
    for cycle, check in zip(report.cycles, report.reference, strict=True):
        counts = appliances[cycle.appliance_id]
        counts["cycles"] += 1
        counts["energy_kwh"] += cycle.energy_kwh
        verdict = check.confirmed if check is not None else None
        if verdict is None:
            counts["without_reference"] += 1
        elif verdict:
            counts["confirmed"] += 1
        else:
            counts["not_confirmed"] += 1
    for run in report.runs:
        if not run.became_cycle and run.end is not None:
            appliances[run.appliance_id]["flickers"] += 1

    totals: CheckCounts = {
        "cycles": sum(c["cycles"] for c in appliances.values()),
        "confirmed": sum(c["confirmed"] for c in appliances.values()),
        "not_confirmed": sum(c["not_confirmed"] for c in appliances.values()),
        "without_reference": sum(c["without_reference"] for c in appliances.values()),
        "flickers": sum(c["flickers"] for c in appliances.values()),
        "energy_kwh": sum(c["energy_kwh"] for c in appliances.values()),
        "confirmation_pct": None,
    }
    for counts in (*appliances.values(), totals):
        counts["energy_kwh"] = round(counts["energy_kwh"], 4)
        rate = confirmation_rate(counts["confirmed"], counts["not_confirmed"])
        counts["confirmation_pct"] = round(rate, 2) if rate is not None else None
    return appliances, totals


def _eligible_rate(counts: CheckCounts) -> float | None:
    confirmed, not_confirmed = counts["confirmed"], counts["not_confirmed"]
    if confirmed + not_confirmed < MIN_CHECKED_CYCLES:
        return None
    return confirmation_rate(confirmed, not_confirmed)


def reference_degraded(current: CheckCounts, history: Iterable[CheckCounts]) -> bool | None:
    """Evaluate absolute and relative drops. None leaves the prior status intact."""
    rate = _eligible_rate(current)
    if rate is None:
        return None
    past = [past_rate for counts in history if (past_rate := _eligible_rate(counts)) is not None]
    return rate < MIN_CONFIRMATION_PCT or (bool(past) and rate < median(past) - MEDIAN_DROP_POINTS)
