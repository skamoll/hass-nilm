"""Backtest replay: cycles, running periods and checks against a reference meter."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from custom_components.hass_nilm.engine import (
    ApplianceProfile,
    Archetype,
    LineSample,
    NilmLineEngine,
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


@pytest.mark.parametrize(
    ("name", "background_w", "step_w", "confirm_s", "phantom_lengths_s", "shown_min"),
    [
        ("Defrost", 1400.0, 250.0, 15, (30, 69), [0.25, 0.90]),
        ("Freezer", 30.0, 70.0, 60, (72, 222), [0.20, 2.70]),
    ],
)
def test_running_energy_hides_phantoms_and_preserves_a_real_cycle(
    name: str,
    background_w: float,
    step_w: float,
    confirm_s: int,
    phantom_lengths_s: tuple[int, int],
    shown_min: list[float],
) -> None:
    t0 = datetime(2026, 12, 2, tzinfo=UTC)
    real_start = t0 + timedelta(seconds=900)
    end = t0 + timedelta(seconds=1860)
    parent = [(t0, background_w)]
    for start_s, length_s in zip((60, 420, 900), (*phantom_lengths_s, 900), strict=True):
        parent.extend(
            [
                (t0 + timedelta(seconds=start_s), background_w + step_w),
                (t0 + timedelta(seconds=start_s + length_s), background_w),
            ]
        )
    profile = replace(
        FRIDGE,
        name=name,
        min_power_w=step_w - 20,
        max_power_w=step_w + 20,
        nominal_power_w=step_w,
        min_on_s=confirm_s,
    )
    config = replace(CFG, median_window=1, skew_hold_s=0.0)
    before = replay_line(config, [profile], parent, start=t0, end=end)
    after = replay_line(
        config, [replace(profile, min_running_energy_kwh=0.005)], parent, start=t0, end=end
    )

    assert [r.duration_min for r in before.runs if not r.became_cycle] == shown_min
    assert len(after.runs) == 1 and after.runs[0].became_cycle
    assert before.runs[-1].start < after.runs[0].start
    assert len(after.cycles) == 1
    assert after.cycles == before.cycles
    assert after.cycles[0].start_time == real_start
    assert after.cycles[0].energy_kwh == pytest.approx(step_w * 900 / 3_600_000, abs=0.0006)


def test_overrun_below_running_energy_threshold_stays_hidden() -> None:
    t0 = datetime(2026, 12, 2, tzinfo=UTC)
    end = t0 + timedelta(seconds=240)
    parent = [
        (t0, 0.0),
        (t0 + timedelta(seconds=60), 50.0),
        (t0 + timedelta(seconds=180), 0.0),
    ]
    profile = replace(FRIDGE, min_on_s=15.0, max_duration_s=75.0, min_cycle_energy_kwh=0.0)
    config = replace(CFG, median_window=1, skew_hold_s=0.0)
    before = replay_line(config, [profile], parent, start=t0, end=end)
    after = replay_line(
        config, [replace(profile, min_running_energy_kwh=0.001)], parent, start=t0, end=end
    )

    assert len(before.runs) == 1 and not before.runs[0].became_cycle
    assert before.runs[0].duration_min == 1.0
    assert after.runs == ()
    assert after.cycles == before.cycles == ()


def test_running_energy_preserves_real_compressor_cycle() -> None:
    parent = _series("p06_12-02T0245")
    start, end = parent[0][0], parent[-1][0]
    before = replay_line(CFG, [FRIDGE], parent, start=start, end=end)
    after = replay_line(
        CFG, [replace(FRIDGE, min_running_energy_kwh=0.004)], parent, start=start, end=end
    )

    assert after.cycles == before.cycles
    assert len(after.runs) == 1 and after.runs[0].became_cycle
    assert after.runs[0].start > before.runs[0].start


def test_running_energy_gates_power_and_keeps_cumulative_energy() -> None:
    config = replace(CFG, median_window=1, skew_hold_s=0.0)
    profile = replace(FRIDGE, min_on_s=15.0, min_running_energy_kwh=0.0004)
    engine = NilmLineEngine(config, [profile])
    t0 = datetime(2026, 12, 2, tzinfo=UTC)
    engine.process_sample(LineSample(t0, 0.0))
    engine.process_sample(LineSample(t0 + timedelta(seconds=15), 50.0))
    frame = engine.process_sample(LineSample(t0 + timedelta(seconds=30), 50.0))
    status = frame.appliances["fridge"]
    assert not status.is_running
    assert status.phase == "off"
    assert status.attributed_power_w == frame.total_inferred_power_w == 0.0
    assert frame.unexplained_power_w == 50.0
    assert status.total_energy_kwh == 0.0002

    frame = engine.process_sample(LineSample(t0 + timedelta(seconds=45), 50.0))
    status = frame.appliances["fridge"]
    assert status.is_running
    assert status.phase == "running"
    assert status.attributed_power_w == frame.total_inferred_power_w == 50.0
    assert frame.unexplained_power_w == 0.0
    assert status.current_cycle_duration_min == 0.5
    assert status.current_cycle_energy_kwh == status.total_energy_kwh == 0.0004
