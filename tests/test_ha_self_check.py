"""Verify reference check wiring in Home Assistant using synthetic recorded power."""

from __future__ import annotations

import importlib.util
from datetime import datetime, timedelta
from pathlib import Path
from threading import get_ident

import pytest

if importlib.util.find_spec("homeassistant") is None:
    pytest.skip("homeassistant package not installed", allow_module_level=True)

from homeassistant import bootstrap, loader
from homeassistant.components.recorder import history
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, EntityCategory
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from custom_components.hass_nilm.const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCE_NAME,
    CONF_APPLIANCES,
    CONF_ARCHETYPE,
    CONF_LINE_NAME,
    CONF_MAX_POWER_W,
    CONF_MEDIAN_WINDOW,
    CONF_MIN_CYCLE_ENERGY_KWH,
    CONF_MIN_ON_S,
    CONF_MIN_POWER_W,
    CONF_PARENT_POWER_ENTITY,
    CONF_SKEW_HOLD_S,
    CONF_SUBMETER_ENTITIES,
    DOMAIN,
)

LINE = "sensor.circuit_power"
REFERENCE = "sensor.clamp_power"


def _entry(parent: str, **data) -> ConfigEntry:
    return ConfigEntry(
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title=parent,
        data={CONF_LINE_NAME: parent, CONF_PARENT_POWER_ENTITY: parent, **data},
        options={},
        source="user",
        unique_id=parent,
        discovery_keys={},
        subentries_data=None,
    )


@pytest.mark.asyncio
async def test_reference_check_publishes_restores_and_clears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parent.parent / "custom_components"
    )
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    await bootstrap.async_from_config_dict({"recorder": {}}, hass)
    await hass.async_start()

    start = dt_util.utcnow() - timedelta(hours=2)
    watts = [(start, 0.0)]
    for n in range(1, 10):
        on = start + timedelta(minutes=10 * n)
        watts.extend([(on, 2000.0), (on + timedelta(minutes=2), 0.0)])
    loop_thread = get_ident()
    reads = []
    confirmed_cycles = False

    def recorded_states(
        _hass: HomeAssistant,
        begin: datetime,
        end: datetime,
        entity: str,
        *,
        no_attributes: bool,
        include_start_time_state: bool,
    ) -> dict[str, list[State]]:
        assert get_ident() != loop_thread
        assert not no_attributes
        assert end - begin <= timedelta(hours=6, microseconds=1)
        reads.append((entity, include_start_time_state))
        if entity == LINE:
            samples = [(t, str(w / 1000)) for t, w in watts]
            unit = "kW"
        else:
            assert entity == REFERENCE
            samples = [(t, str(300 + w if confirmed_cycles else 300)) for t, w in watts[:-2]]
            samples.append((watts[-2][0] - timedelta(minutes=1), STATE_UNAVAILABLE))
            unit = "W"
        return {
            entity: [
                State(entity, val, {"unit_of_measurement": unit}, last_updated=ts)
                for ts, val in samples
                if begin < ts < end
            ]
        }

    monkeypatch.setattr(history, "state_changes_during_period", recorded_states)

    async def run(entry: ConfigEntry) -> dict:
        return await hass.services.async_call(
            DOMAIN,
            "run_self_check",
            {"config_entry_id": entry.entry_id},
            blocking=True,
            return_response=True,
        )

    try:
        line = _entry(
            LINE,
            **{
                CONF_MEDIAN_WINDOW: 1,
                CONF_SKEW_HOLD_S: 0.0,
                CONF_APPLIANCES: [
                    {
                        CONF_APPLIANCE_ID: "kettle",
                        CONF_APPLIANCE_NAME: "Kettle",
                        CONF_ARCHETYPE: "step",
                        CONF_MIN_POWER_W: 1800.0,
                        CONF_MAX_POWER_W: 2400.0,
                        CONF_MIN_ON_S: 0.0,
                        CONF_MIN_CYCLE_ENERGY_KWH: 0.0,
                    }
                ],
            },
        )
        await hass.config_entries.async_add(line)
        await hass.async_block_till_done()
        assert line.state is ConfigEntryState.LOADED
        registry = er.async_get(hass)
        kettle_uid = f"{line.entry_id}_kettle_reference_confirmation"
        assert registry.async_get_entity_id("sensor", DOMAIN, kettle_uid) is None
        assert await run(line) == {"skipped": "no reference meter"}
        assert not reads

        upstream = _entry(REFERENCE, **{CONF_SUBMETER_ENTITIES: [LINE]})
        await hass.config_entries.async_add(upstream)
        await hass.async_block_till_done()
        kettle_sensor = registry.async_get_entity_id("sensor", DOMAIN, kettle_uid)
        line_sensor = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{line.entry_id}_line_reference_confirmation_total"
        )
        assert kettle_sensor and line_sensor
        assert registry.async_get(kettle_sensor).entity_category is EntityCategory.DIAGNOSTIC
        assert await run(upstream) == {"skipped": "no reference meter"}

        result = await run(line)
        assert result["reference_entity"] == REFERENCE
        assert datetime.fromisoformat(result["end"]) - datetime.fromisoformat(
            result["start"]
        ) == timedelta(hours=24)
        assert result["appliances"]["kettle"] == result["totals"]
        assert result["totals"] == {
            "cycles": 9,
            "confirmed": 0,
            "not_confirmed": 8,
            "without_reference": 1,
            "flickers": 0,
            "energy_kwh": pytest.approx(0.6, abs=0.005),
            "confirmation_pct": 0.0,
        }
        assert reads.count((LINE, True)) == reads.count((REFERENCE, True)) == 1
        assert reads.count((LINE, False)) == reads.count((REFERENCE, False)) == 4
        assert float(hass.states.get(kettle_sensor).state) == 0.0
        assert hass.states.get(kettle_sensor).attributes["without_reference"] == 1
        assert hass.states.get(line_sensor).attributes["start"] == result["start"]
        issues = ir.async_get(hass)
        issue_id = f"reference_confirmation_{line.entry_id}_kettle"
        issue = issues.async_get_issue(DOMAIN, issue_id)
        assert issue and not issue.is_fixable
        assert issue.translation_placeholders["checked"] == "8"

        assert await hass.config_entries.async_reload(line.entry_id)
        await hass.async_block_till_done()
        assert float(hass.states.get(kettle_sensor).state) == 0.0
        assert hass.states.get(line_sensor).attributes["end"] == result["end"]
        assert issues.async_get_issue(DOMAIN, issue_id)

        confirmed_cycles = True
        manager = hass.data[DOMAIN][line.entry_id].self_check
        await manager._scheduled_run(dt_util.now())
        assert float(hass.states.get(kettle_sensor).state) == 100.0
        assert hass.states.get(line_sensor).attributes["confirmed"] == 8
        assert issues.async_get_issue(DOMAIN, issue_id) is None

        await hass.config_entries.async_remove(upstream.entry_id)
        await hass.async_block_till_done()
        assert hass.states.get(kettle_sensor).state == STATE_UNAVAILABLE
        assert await run(line) == {"skipped": "no reference meter"}

        await hass.config_entries.async_remove(line.entry_id)
        assert not hass.services.has_service(DOMAIN, "run_self_check")
        assert not (tmp_path / ".storage" / f"{DOMAIN}.reference_check.{line.entry_id}").exists()
    finally:
        await hass.async_stop(force=True)
