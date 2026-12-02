"""Known switched loads: parsing, state-to-watts and subtraction from the residual."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from custom_components.hass_nilm.engine import (
    KnownLoad,
    LineSample,
    ResidualTracker,
    SourceLineConfig,
    SubmeterReading,
    known_load_power,
    parse_known_loads,
)

T0 = datetime(2026, 12, 1, 14, 0, 0, tzinfo=UTC)
GARAJE = KnownLoad("switch.garaje_light_luz_principal", 110.0)


def test_parse_json_and_list() -> None:
    raw = '[{"entity_id": "switch.garaje_light_luz_principal", "power_w": 110}]'
    assert parse_known_loads(raw) == (GARAJE,)
    assert parse_known_loads([{"entity_id": GARAJE.entity_id, "power_w": "110"}]) == (GARAJE,)
    assert parse_known_loads("") == ()
    assert parse_known_loads(None) == ()


@pytest.mark.parametrize(
    "raw",
    [
        "{not json",
        '{"entity_id": "light.a", "power_w": 1}',
        '[{"entity_id": "light.a"}]',
        '[{"entity_id": "nodot", "power_w": 5}]',
        '[{"entity_id": "light.a", "power_w": 0}]',
        '[{"entity_id": "light.a", "power_w": 5}, {"entity_id": "light.a", "power_w": 6}]',
    ],
)
def test_parse_rejects_bad_input(raw: str) -> None:
    with pytest.raises(ValueError):
        parse_known_loads(raw)


def test_power_by_state() -> None:
    assert known_load_power(GARAJE, "on") == 110.0
    assert known_load_power(GARAJE, "ON") == 110.0
    assert known_load_power(GARAJE, "off") == 0.0
    assert known_load_power(GARAJE, "unavailable") is None
    assert known_load_power(GARAJE, None) is None


def test_residual_ignores_known_light() -> None:
    """A 110 W light switched on by HA must not appear in the residual."""
    cfg = SourceLineConfig(line_id="p07", name="P07", skew_hold_s=0.0, median_window=1)
    tracker = ResidualTracker(cfg)

    def step(seconds: float, parent_w: float, light_state: str) -> float:
        ts = T0 + timedelta(seconds=seconds)
        subs = (
            SubmeterReading(f"known:{GARAJE.entity_id}", known_load_power(GARAJE, light_state), ts),
        )
        return tracker.update(LineSample(ts, parent_w, subs)).raw_residual_w

    assert step(0, 150.0, "off") == 150.0
    assert step(5, 262.0, "on") == pytest.approx(152.0)
    assert step(30, 151.0, "off") == 151.0


def test_media_player_is_on_unless_off() -> None:
    tv = KnownLoad("media_player.television", 94.0)
    for state in ("playing", "paused", "idle", "on", "buffering"):
        assert known_load_power(tv, state) == 94.0
    assert known_load_power(tv, "off") == 0.0
    assert known_load_power(tv, "standby") == 0.0
    assert known_load_power(tv, "unavailable") is None
