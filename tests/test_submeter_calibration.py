"""Opt-in scaling of sub-meters that read higher than the parent meter.

On 2026-12-01 the Tongou breaker meters summed +4-10 % above the Shelly EM Gen3 RCD
channel, flattening the RCD line's residual to 0 W. Scaling is off by default so the
energy audit keeps showing the raw disagreement.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.hass_nilm.engine import (
    LineSample,
    ResidualTracker,
    SourceLineConfig,
    SubmeterReading,
)

T0 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


def _run(auto: bool) -> list:
    cfg = SourceLineConfig(
        line_id="id1", name="ID1", skew_hold_s=0.0, median_window=1, auto_calibrate_submeters=auto
    )
    tracker = ResidualTracker(cfg)
    out = []
    for i in range(120):
        ts = T0 + timedelta(seconds=15 * i)
        # Parent 300 W; the only sub-meter reads 10 % high (330 W) for the same load.
        sub = (SubmeterReading("sensor.tongou", 330.0, ts),)
        out.append(tracker.update(LineSample(ts, 300.0, sub)))
    return out


def test_calibration_is_off_by_default() -> None:
    assert SourceLineConfig(line_id="x", name="x").auto_calibrate_submeters is False
    res = _run(auto=False)[-1]
    assert res.submeter_scale == 1.0
    assert res.submeters_power_w == 330.0


def test_calibration_converges_when_enabled() -> None:
    res = _run(auto=True)[-1]
    assert 0.89 <= res.submeter_scale <= 0.92
    assert abs(res.submeters_power_w - 300.0) <= 5.0
