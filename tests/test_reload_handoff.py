"""A config-entry reload must not lose a cycle that is already running (2026-12-01 bug).

Seen live: the combi fridge compressor was running on P04 when the entry reloaded at
18:27; the fresh engine started every detector ``off`` and the cycle vanished.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from custom_components.hass_nilm.engine import (
    ApplianceProfile,
    Archetype,
    LineSample,
    NilmLineEngine,
    SourceLineConfig,
)

T0 = datetime(2026, 12, 1, 20, 24, 0, tzinfo=UTC)
CFG = SourceLineConfig(line_id="p06", name="P06", skew_hold_s=0.0, median_window=1)
FRIDGE = ApplianceProfile(
    appliance_id="nevera_arriba",
    name="Nevera arriba",
    archetype=Archetype.STEP,
    min_power_w=35.0,
    max_power_w=110.0,
    edge_tolerance_w=20.0,
    min_on_s=30.0,
    min_cycle_energy_kwh=0.001,
)


def _feed(engine: NilmLineEngine, start_s: int, end_s: int, watts: float, cycles=None):
    frame = None
    for sec in range(start_s, end_s, 10):
        frame = engine.process_sample(LineSample(T0 + timedelta(seconds=sec), watts))
        if cycles is not None:
            cycles.extend(frame.completed_cycles)
    return frame


def _running_engine() -> NilmLineEngine:
    engine = NilmLineEngine(CFG, [FRIDGE])
    _feed(engine, 0, 60, 120.0)
    frame = _feed(engine, 60, 600, 170.0)  # compressor on: +50 W
    assert frame.appliances["nevera_arriba"].is_running
    return engine


def test_fresh_engine_loses_running_cycle() -> None:
    """The bug: a brand-new engine treats the running compressor as baseline."""
    _running_engine()
    fresh = NilmLineEngine(CFG, [FRIDGE])
    frame = _feed(fresh, 600, 1600, 170.0)
    assert not frame.appliances["nevera_arriba"].is_running
    cycles: list = []
    _feed(fresh, 1600, 1700, 120.0, cycles)
    assert cycles == []


def test_reload_keeps_running_cycle_and_closes_it() -> None:
    old = _running_engine()
    new = NilmLineEngine(CFG, [FRIDGE])
    assert new.adopt_runtime_state(old) == ("nevera_arriba",)

    frame = _feed(new, 600, 1600, 170.0)
    assert frame.appliances["nevera_arriba"].is_running
    cycles: list = []
    frame = _feed(new, 1600, 1700, 120.0, cycles)
    assert not frame.appliances["nevera_arriba"].is_running
    assert len(cycles) == 1
    assert cycles[0].duration_min > 20


def test_changed_profile_restarts_detector_but_keeps_energy() -> None:
    old = _running_engine()
    energy = old._detectors["nevera_arriba"].total_energy_kwh
    assert energy > 0
    tuned = replace(FRIDGE, max_power_w=120.0)
    new = NilmLineEngine(CFG, [tuned])
    assert new.adopt_runtime_state(old) == ()
    assert new._detectors["nevera_arriba"].total_energy_kwh == energy


def test_changed_line_config_keeps_detectors_resets_residual() -> None:
    old = _running_engine()
    new = NilmLineEngine(replace(CFG, name="P06 potencia piso"), [FRIDGE])
    assert new.adopt_runtime_state(old) == ("nevera_arriba",)
    assert new._residual is not old._residual
