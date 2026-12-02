"""The latched step follows the appliance, not the whole circuit (real freezer traces).

Freezer on P03 (Tongou TS011F), 2026-12-01/02. The circuit has a 22-36 W base and other
loads. Tracking the absolute residual while running let that base creep into the latched
step (71 -> 90 W), so the real 65-70 W stop edge stopped matching and cycles ran on until
the circuit happened to drop below 55 % of min power, minutes later.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from custom_components.hass_nilm.engine import (
    ApplianceProfile,
    Archetype,
    SourceLineConfig,
    replay_line,
)

FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "real_compressor_starts_2026-12-02.json").read_text()
)
FREEZER = ApplianceProfile(
    appliance_id="freezer",
    name="Freezer",
    archetype=Archetype.STEP,
    min_power_w=60.0,
    max_power_w=100.0,
    edge_tolerance_w=25.0,
    min_on_s=60.0,
    max_on_s=7200.0,
    min_cycle_energy_kwh=0.01,
)


def _series(key: str) -> list[tuple[datetime, float]]:
    out = []
    for t, v in FIXTURES[key]:
        try:
            out.append((datetime.fromtimestamp(float(t), UTC), float(v)))
        except ValueError:
            continue  # unavailable / unknown: the coordinator skips them too
    return out


def _at(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC)


@pytest.mark.parametrize(
    ("key", "real_stops"),
    [
        # Base level of the circuit creeping into the step; stops at 21:56:08 and 22:29:34.
        ("p03stop_12-01T2120", [1796158568.5, 1796160574.0]),
        # A second 60-80 W load joins mid-cycle; the freezer stops at 02:37:49.
        ("p03stop_12-02T0205", [1796175469.0]),
    ],
)
def test_freezer_cycle_ends_at_its_own_stop(key: str, real_stops: list[float]) -> None:
    series = _series(key)
    report = replay_line(
        SourceLineConfig(line_id="p03", name="P03"),
        [FREEZER],
        series,
        start=series[0][0],
        end=series[-1][0] + timedelta(minutes=2),
    )
    assert len(report.cycles) == len(real_stops)
    for cycle, stop in zip(report.cycles, real_stops, strict=True):
        assert abs((cycle.end_time - _at(stop)).total_seconds()) <= 30
        assert 13.5 <= cycle.duration_min <= 16.0
