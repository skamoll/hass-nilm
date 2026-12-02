"""Compressor starts with an inrush spike must be detected whatever the heartbeat timing.

Real traces from 2026-12-02 (Tongou TS011F meters, Home Assistant recorder). With only the
15 s ramp window, a start spike (0.3-1.2 kW for 1-5 s) followed by sparse samples left the
window holding the spike instead of the rest level, and whether the start was recognised
depended on where the 15 s coordinator heartbeat fell.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from custom_components.hass_nilm.engine import (
    ApplianceProfile,
    Archetype,
    LineSample,
    NilmLineEngine,
    SourceLineConfig,
)

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "real_compressor_starts_2026-12-02.json").read_text()
)

PROFILES = {
    # Upstairs fridge on P06: +45-50 W, ~26 min.
    "p06": ApplianceProfile(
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
    ),
    # Freezer on P03: +70-75 W, ~14 min.
    "p03": ApplianceProfile(
        appliance_id="fridge",
        name="Freezer",
        archetype=Archetype.STEP,
        min_power_w=60.0,
        max_power_w=100.0,
        edge_tolerance_w=25.0,
        min_on_s=60.0,
        max_on_s=7200.0,
        min_cycle_energy_kwh=0.01,
    ),
    # Combi fridge on P04: +60-67 W, ~38 min.
    "p04": ApplianceProfile(
        appliance_id="fridge",
        name="Combi",
        archetype=Archetype.STEP,
        min_power_w=50.0,
        max_power_w=130.0,
        edge_tolerance_w=25.0,
        min_on_s=60.0,
        max_on_s=14400.0,
        min_cycle_energy_kwh=0.02,
    ),
}

# (fixture, expected cycles, minimum and maximum duration in minutes)
CASES = [
    ("p06_12-01T2325", 1, 26.0, 27.0),
    ("p06_12-02T0105", 1, 25.8, 26.6),
    ("p06_12-02T0245", 1, 25.2, 26.0),
    ("p03_12-01T2345", 2, 14.0, 14.8),
    ("p03_12-02T0405", 1, 13.8, 14.3),
    ("p04_12-02T0140", 1, 37.8, 38.2),
]


def _samples(key: str, offset_s: float | None) -> list[LineSample]:
    """Feed recorder states plus the coordinator's 15 s heartbeat.

    ``offset_s=None`` models Home Assistant: every state event reschedules the refresh,
    so the heartbeat fires 15 s after the latest sample. A number places it on a fixed
    15 s grid shifted by that offset.
    """
    rows = [(float(t), float(v)) for t, v in FIXTURES[key]]
    t_end = rows[-1][0] + 120.0
    events = [t for t, _ in rows]
    if offset_s is None:
        times: list[float] = []
        nxt = 0
        t = events[0]
        while t <= t_end:
            times.append(t)
            tick = t + 15.0
            while nxt < len(events) and events[nxt] <= t:
                nxt += 1
            t = min(tick, events[nxt]) if nxt < len(events) else tick
    else:
        ticks = [events[0] + offset_s + 15.0 * k for k in range(int((t_end - events[0]) / 15) + 1)]
        times = sorted(set(events) | set(ticks))
    samples = []
    i = 0
    for t in times:
        while i + 1 < len(rows) and rows[i + 1][0] <= t:
            i += 1
        samples.append(LineSample(datetime.fromtimestamp(t, UTC), rows[i][1]))
    return samples


def _replay(key: str, offset_s: float | None) -> list:
    engine = NilmLineEngine(SourceLineConfig(line_id="l", name="l"), [PROFILES[key[:3]]])
    cycles = []
    for sample in _samples(key, offset_s):
        frame = engine.process_sample(sample)
        cycles.extend(frame.completed_cycles)
    return cycles


@pytest.mark.parametrize(("key", "count", "min_min", "max_min"), CASES)
@pytest.mark.parametrize("offset_s", [None, 0.0, 5.0, 10.0])
def test_start_after_spike_is_detected_at_any_heartbeat(
    key: str, count: int, min_min: float, max_min: float, offset_s: float | None
) -> None:
    cycles = _replay(key, offset_s)
    assert len(cycles) == count, [(c.start_time, c.duration_min) for c in cycles]
    for cycle in cycles:
        assert min_min <= cycle.duration_min <= max_min


def test_cycle_start_does_not_depend_on_heartbeat() -> None:
    starts = {off: _replay("p06_12-02T0245", off)[0].start_time for off in (None, 0.0, 5.0, 10.0)}
    spread = max(starts.values()) - min(starts.values())
    assert spread <= timedelta(seconds=15)


def test_running_compressor_survives_restart_mid_trace() -> None:
    samples = _samples("p06_12-02T0245", None)
    split = len(samples) // 2
    config = SourceLineConfig(line_id="p06", name="P06")
    engine = NilmLineEngine(config, [PROFILES["p06"]])
    frames = [engine.process_sample(sample) for sample in samples[:split]]
    assert frames[-1].appliances["fridge"].is_running
    assert not any(frame.completed_cycles for frame in frames)

    snapshot = json.loads(
        json.dumps(engine.snapshot_runtime_state(saved_at=samples[split - 1].timestamp.timestamp()))
    )
    restarted = NilmLineEngine(config, [PROFILES["p06"]])
    assert restarted.restore_runtime_state(snapshot, now=samples[split].timestamp.timestamp()) == (
        "fridge",
    )
    completed = []
    for sample in samples[split:]:
        continuous_frame = engine.process_sample(sample)
        restarted_frame = restarted.process_sample(sample)
        assert restarted_frame.appliances == continuous_frame.appliances
        assert restarted_frame.completed_cycles == continuous_frame.completed_cycles
        completed.extend(restarted_frame.completed_cycles)
    assert len(completed) == 1
    assert 25.2 <= completed[0].duration_min <= 26.0


def test_sustained_high_load_dip_is_not_a_start() -> None:
    """An air fryer swinging 1.55-1.9 kW must not look like a microwave start from rest."""
    microwave = ApplianceProfile(
        appliance_id="microwave",
        name="Microwave",
        archetype=Archetype.STEP,
        min_power_w=1100.0,
        max_power_w=1450.0,
        edge_tolerance_w=150.0,
        min_on_s=20.0,
        max_on_s=600.0,
        min_cycle_energy_kwh=0.005,
    )
    engine = NilmLineEngine(SourceLineConfig(line_id="l", name="l"), [microwave])
    t0 = datetime(2026, 12, 2, 6, 5, 0, tzinfo=UTC)
    # Rest at 0 W, then the fryer: high most of the time with short dips to ~1.5 kW.
    trace = [(0, 0.0), (30, 0.0), (57, 1806.0), (62, 1794.0), (66, 1490.0)]
    trace += [(66 + 10 * k, 1790.0 if k % 2 else 1480.0) for k in range(1, 12)]
    running = False
    for sec, watts in trace:
        frame = engine.process_sample(LineSample(t0 + timedelta(seconds=sec), watts))
        running = running or frame.appliances["microwave"].is_running
    assert not running
