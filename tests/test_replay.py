"""Backtest replay: cycles, running periods and checks against a reference meter."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

from custom_components.hass_nilm.engine import (
    ApplianceProfile,
    Archetype,
    SourceLineConfig,
    replay_line,
)

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "real_compressor_starts_2026-12-02.json").read_text()
)
CFG = SourceLineConfig(line_id="p06", name="P06")
FRIDGE = ApplianceProfile(
    appliance_id="fridge",
    name="Fridge",
    archetype=Archetype.STEP,
    min_power_w=35.0,
    max_power_w=110.0,
    nominal_power_w=50.0,
    edge_tolerance_w=30.0,
    min_on_s=60.0,
    max_on_s=3000.0,
    min_cycle_energy_kwh=0.01,
)


def _series(key: str) -> list[tuple[datetime, float]]:
    return [(datetime.fromtimestamp(float(t), UTC), float(v)) for t, v in FIXTURES[key]]


def test_replay_finds_real_cycle_and_its_running_period() -> None:
    parent = _series("p06_12-02T0245")
    report = replay_line(CFG, [FRIDGE], parent, start=parent[0][0], end=parent[-1][0])
    assert len(report.cycles) == 1
    assert 25.0 <= report.cycles[0].duration_min <= 26.0
    assert len(report.runs) == 1
    assert report.runs[0].became_cycle
    assert report.reference == (None,)


def test_warm_up_history_is_not_reported() -> None:
    parent = _series("p06_12-02T0245")
    late = parent[-1][0] - timedelta(seconds=30)  # after the 02:20:45 stop
    report = replay_line(CFG, [FRIDGE], parent, start=late, end=parent[-1][0])
    assert report.cycles == ()


def test_reference_meter_confirms_edges() -> None:
    """A whole-RCD meter that sees the same step (plus other steady loads) confirms it."""
    parent = _series("p06_12-02T0245")
    reference = [(t, w + 140.0) for t, w in parent]
    report = replay_line(
        CFG, [FRIDGE], parent, start=parent[0][0], end=parent[-1][0], reference=reference
    )
    check = report.reference[0]
    assert check is not None
    assert check.start_step_w is not None and check.start_step_w > 40
    assert check.end_step_w is not None and check.end_step_w > 40
    assert check.confirmed is True


def test_reference_meter_that_saw_nothing_does_not_confirm() -> None:
    parent = _series("p06_12-02T0245")
    flat = [(parent[0][0], 300.0)]
    report = replay_line(
        CFG, [FRIDGE], parent, start=parent[0][0], end=parent[-1][0], reference=flat
    )
    assert report.reference[0] is not None
    assert report.reference[0].confirmed is False


def test_short_flicker_is_reported_as_run_without_cycle() -> None:
    """A step that confirms but ends below the cycle energy shows up only as a run."""
    t0 = datetime(2026, 12, 2, 5, 0, 0, tzinfo=UTC)
    parent = [(t0, 55.0), (t0 + timedelta(minutes=3), 113.0), (t0 + timedelta(minutes=7), 55.0)]
    report = replay_line(CFG, [FRIDGE], parent, start=t0, end=t0 + timedelta(minutes=10))
    assert report.cycles == ()
    assert len(report.runs) == 1
    assert not report.runs[0].became_cycle
    assert report.runs[0].duration_min is not None and report.runs[0].duration_min < 5
