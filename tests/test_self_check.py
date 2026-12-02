"""Pure-Python reference confirmation tests."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.hass_nilm.engine import (
    CompletedCycle,
    ReferenceCheck,
    ReplayReport,
    ReplayRun,
)
from custom_components.hass_nilm.engine.self_check import (
    CheckCounts,
    confirmation_rate,
    reference_degraded,
    summarize_reference,
)


def _counts(confirmed: int, rejected: int, missing: int = 0) -> CheckCounts:
    return {
        "cycles": confirmed + rejected + missing,
        "confirmed": confirmed,
        "not_confirmed": rejected,
        "without_reference": missing,
        "flickers": 0,
        "energy_kwh": 0.0,
        "confirmation_pct": confirmation_rate(confirmed, rejected),
    }


def test_summary_uses_pooled_checked_counts_and_excludes_ongoing_runs() -> None:
    start = datetime(2026, 12, 2, tzinfo=UTC)
    end = start + timedelta(minutes=10)
    cycle = CompletedCycle("fridge", "Fridge", start, end, 10.0, 0.012, 72.0, 0, ())
    good = ReferenceCheck(72.0, 72.0, 72.0)
    bad = ReferenceCheck(0.0, 72.0, 72.0)
    missing = ReferenceCheck(72.0, None, 72.0)
    report = ReplayReport(
        start,
        end,
        0,
        (cycle, cycle, cycle, replace(cycle, appliance_id="freezer", energy_kwh=0.024)),
        (
            ReplayRun("fridge", start, end, True),
            ReplayRun("fridge", start, end, False),
            ReplayRun("fridge", end, None, False),
        ),
        (good, bad, missing, good),
        ("fridge",),
    )
    appliances, totals = summarize_reference(report, ("fridge", "freezer", "idle"))
    assert appliances["fridge"] == {
        **_counts(1, 1, 1),
        "flickers": 1,
        "energy_kwh": 0.036,
    }
    assert appliances["idle"] == _counts(0, 0)
    assert totals == {
        **_counts(2, 1, 1),
        "energy_kwh": 0.06,
        "flickers": 1,
        "confirmation_pct": 66.67,
    }


@pytest.mark.parametrize(
    ("current", "past", "degraded"),
    [
        (_counts(0, 7, 100), [], None),
        (_counts(4, 4), [], True),
        (_counts(6, 4), [], False),
        (_counts(3, 5), [_counts(0, 10)], True),
        (_counts(6, 2), [_counts(10, 0)], False),
        (_counts(7, 3), [_counts(10, 0)], True),
        (_counts(7, 3), [_counts(10, 0), _counts(9, 1)], False),
        (_counts(7, 3), [_counts(7, 0, 20)], False),
        (_counts(7, 3), [_counts(10, 0), _counts(10, 0), _counts(0, 10)], True),
    ],
)
def test_reference_degraded(
    current: CheckCounts, past: list[CheckCounts], degraded: bool | None
) -> None:
    assert reference_degraded(current, past) is degraded
