"""Silent sub-meters and daily energy balance."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

from custom_components.hass_nilm.engine.energy_audit import (
    DailyEnergyBalance,
    SilentSubmeterDetector,
)

T0 = datetime(2026, 12, 1, 13, 10, 0, tzinfo=UTC)


def _ts(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def test_hob_silent_for_minutes_is_detected() -> None:
    """Real case 2026-12-01: power stuck at 6 W while the counter advanced at ~2.3 kW."""
    det = SilentSubmeterDetector()
    kwh = 1247.19
    verdict = None
    for s in range(0, 720, 30):
        verdict = det.update(_ts(s), 6.0, round(kwh, 2))
        kwh += 2300 * 30 / 3_600_000
    assert verdict is not None and verdict.silent
    assert 2000 < verdict.energy_w < 2600


def test_honest_submeter_is_not_flagged() -> None:
    det = SilentSubmeterDetector()
    kwh = 100.0
    verdict = None
    for s in range(0, 720, 30):
        verdict = det.update(_ts(s), 2300.0, round(kwh, 2))
        kwh += 2300 * 30 / 3_600_000
    assert verdict is not None and not verdict.silent


def test_small_load_below_counter_resolution_is_not_flagged() -> None:
    """60 W barely moves a 0.01 kWh counter; it must not raise false alarms."""
    det = SilentSubmeterDetector()
    kwh = 50.0
    verdict = None
    for s in range(0, 720, 30):
        verdict = det.update(_ts(s), 60.0, round(kwh, 2))
        kwh += 60 * 30 / 3_600_000
    assert verdict is not None and not verdict.silent


def test_counter_reset_starts_over() -> None:
    det = SilentSubmeterDetector()
    det.update(_ts(0), 6.0, 1247.4)
    v = det.update(_ts(700), 6.0, 0.01)
    assert not v.silent and v.energy_w is None


def test_no_energy_entity_never_flags() -> None:
    assert not SilentSubmeterDetector().update(_ts(0), 0.0, None).silent


def test_daily_balance_signed_and_resets() -> None:
    bal = DailyEnergyBalance()
    d1, d2 = date(2026, 12, 1), date(2026, 12, 2)
    snap = None
    for s in range(0, 3601, 300):
        snap = bal.update(_ts(s), d1, 166.0, 183.0)
    assert snap is not None
    assert snap.parent_kwh == 0.166 and snap.submeters_kwh == 0.183
    assert snap.imbalance_kwh == -0.017
    assert snap.closure_pct == 110.2
    assert bal.update(_ts(7200), d2, 166.0, 183.0).parent_kwh == 0.0


def test_daily_balance_skips_long_gaps() -> None:
    bal = DailyEnergyBalance(max_gap_s=900)
    d = date(2026, 12, 1)
    bal.update(_ts(0), d, 1000.0, 0.0)
    assert bal.update(_ts(3600), d, 1000.0, 0.0).parent_kwh == 0.0
