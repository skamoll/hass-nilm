"""Opt-in scaling of sub-meters against the parent meter, from energy over hours.

On 2026-12-01 the Tongou breaker meters looked +4-10 % above the Shelly EM Gen3 RCD
channel instant by instant, but over 24 h the energy gap was only +3.0 % (ID1) and
+0.8 % (ID2): most of the instant gap was reporting lag. An instant-based scale fell to
its 0.85 floor and created a fake 11-12 % residual; the scale now follows energy.
Scaling is off by default so the energy audit keeps showing the raw disagreement.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from custom_components.hass_nilm.engine import (
    LineSample,
    NilmLineEngine,
    ResidualTracker,
    SourceLineConfig,
    SubmeterReading,
)

T0 = datetime(2026, 12, 2, 12, 0, 0, tzinfo=UTC)


def _tracker(auto: bool) -> ResidualTracker:
    return ResidualTracker(
        SourceLineConfig(
            line_id="id1",
            name="ID1",
            skew_hold_s=0.0,
            median_window=1,
            auto_calibrate_submeters=auto,
        )
    )


def _run(tracker: ResidualTracker, samples) -> list:
    out = []
    for i, (parent_w, sub_w) in enumerate(samples):
        ts = T0 + timedelta(seconds=15 * i)
        out.append(
            tracker.update(LineSample(ts, parent_w, (SubmeterReading("sensor.tongou", sub_w, ts),)))
        )
    return out


def test_calibration_is_off_by_default() -> None:
    assert SourceLineConfig(line_id="x", name="x").auto_calibrate_submeters is False
    res = _run(_tracker(False), [(300.0, 330.0)] * 960)[-1]
    assert res.submeter_scale == 1.0
    assert res.submeters_power_w == 330.0


def test_calibration_follows_energy_gain() -> None:
    # 4 h of a sub-meter reading 10 % high: scale -> 300 / 330.
    res = _run(_tracker(True), [(300.0, 330.0)] * 960)[-1]
    assert abs(res.submeter_scale - 300.0 / 330.0) < 0.005
    assert abs(res.submeters_power_w - 300.0) <= 2.0


def test_reporting_lag_does_not_bias_the_scale() -> None:
    # Same meters (no gain error); a 500 W load switches every 5 min and the sub-meter
    # reports each change one sample (15 s) late. Instant comparisons would see the
    # sub-meter above the parent at every switch-off; energy does not.
    samples = []
    for i in range(960):
        on_parent = (i // 20) % 2 == 0
        on_sub = ((i - 1) // 20) % 2 == 0 if i > 0 else on_parent
        samples.append((100.0 + 500.0 * on_parent, 100.0 + 500.0 * on_sub))
    res = _run(_tracker(True), samples)[-1]
    assert res.submeter_scale > 0.99


def test_calibration_persists_across_restart() -> None:
    import json

    cfg = SourceLineConfig(
        line_id="id1",
        name="ID1",
        skew_hold_s=0.0,
        median_window=1,
        auto_calibrate_submeters=True,
    )
    engine = NilmLineEngine(cfg, (), source_inputs=("sensor.id1", ("sensor.tongou",), ()))
    for i in range(960):
        ts = T0 + timedelta(seconds=15 * i)
        res = engine.process_sample(
            LineSample(ts, 300.0, (SubmeterReading("sensor.tongou", 330.0, ts),))
        )
    learned_scale = res.submeter_scale
    assert abs(learned_scale - 300.0 / 330.0) < 0.005

    saved_at = (T0 + timedelta(seconds=15 * 959)).timestamp()
    snapshot = json.loads(json.dumps(engine.snapshot_runtime_state(saved_at=saved_at)))

    # Even if HA was down for 30 min (> detector max age), calibration still restores.
    restarted = NilmLineEngine(cfg, (), source_inputs=("sensor.id1", ("sensor.tongou",), ()))
    restarted.restore_runtime_state(snapshot, now=saved_at + 1800)
    ts_next = T0 + timedelta(seconds=15 * 960 + 1800)
    res_after = restarted.process_sample(
        LineSample(ts_next, 300.0, (SubmeterReading("sensor.tongou", 330.0, ts_next),))
    )
    assert abs(res_after.submeter_scale - learned_scale) < 0.002

    # Different submeters must not reuse old calibration.
    other = NilmLineEngine(cfg, (), source_inputs=("sensor.id1", ("sensor.other",), ()))
    other.restore_runtime_state(snapshot, now=saved_at + 30)
    res_other = other.process_sample(
        LineSample(ts_next, 300.0, (SubmeterReading("sensor.other", 330.0, ts_next),))
    )
    assert res_other.submeter_scale == 1.0
