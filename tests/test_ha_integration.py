"""End-to-end Home Assistant Core integration tests for Hass-NILM."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

if importlib.util.find_spec("homeassistant") is None:
    pytest.skip("homeassistant package not installed", allow_module_level=True)

from homeassistant import bootstrap, loader
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from custom_components.hass_nilm.const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCE_NAME,
    CONF_APPLIANCES,
    CONF_ARCHETYPE,
    CONF_EDGE_TOLERANCE_W,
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
    EVENT_CYCLE_FINISHED,
)
from custom_components.hass_nilm.diagnostics import async_get_config_entry_diagnostics


@pytest.mark.asyncio
async def test_ha_end_to_end_disaggregation_services_and_unload(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Verify live HA state disaggregation (kW + W), cycle event, services, and unload."""
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parent.parent / "custom_components"
    )
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    await bootstrap.async_from_config_dict({}, hass)
    await hass.async_start()

    finished_events: list[dict] = []

    @callback
    def _on_cycle(ev: Event) -> None:
        finished_events.append(dict(ev.data))

    hass.bus.async_listen(EVENT_CYCLE_FINISHED, _on_cycle)

    try:
        # Parent sensor in kW (0.6 kW = 600 W), child known plug in W (500 W) -> 100 W residual
        hass.states.async_set("sensor.home_mains_power", "0.6", {"unit_of_measurement": "kW"})
        hass.states.async_set("sensor.plug_termo_power", "500", {"unit_of_measurement": "W"})

        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="Home Mains",
            data={
                CONF_LINE_NAME: "Home Mains",
                CONF_PARENT_POWER_ENTITY: "sensor.home_mains_power",
                CONF_SUBMETER_ENTITIES: ["sensor.plug_termo_power"],
                CONF_SKEW_HOLD_S: 0.0,
                CONF_MEDIAN_WINDOW: 1,
            },
            options={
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
                ]
            },
            source="user",
            unique_id="sensor.home_mains_power_home_mains",
            discovery_keys={},
            subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()

        assert entry.state is ConfigEntryState.LOADED
        ent_reg = er.async_get(hass)
        entities = er.async_entries_for_config_entry(ent_reg, entry.entry_id)
        unique_suffixes = {e.unique_id.removeprefix(f"{entry.entry_id}_") for e in entities}
        assert {
            "line_residual_power",
            "line_submeters_power",
            "line_inferred_power",
            "line_unexplained_power",
            "line_skew_guard_active",
            "kettle_running",
            "kettle_power",
            "kettle_energy",
            "kettle_phase",
            "kettle_last_cycle",
        } <= unique_suffixes

        # Appliance devices hang from the SourceLine device by registry id (no via_device).
        dev_reg = dr.async_get(hass)
        line_dev = dev_reg.async_get_device_by_identifier((DOMAIN, entry.entry_id), entry.entry_id)
        kettle_dev = dev_reg.async_get_device_by_identifier(
            (DOMAIN, f"{entry.entry_id}_kettle"), entry.entry_id
        )
        assert line_dev is not None
        assert kettle_dev is not None
        assert kettle_dev.via_device_id == line_dev.id
        assert "via_device" not in caplog.text

        coord = hass.data[DOMAIN][entry.entry_id]
        assert coord.data is not None
        assert coord.data.filtered_residual_w == 100.0
        assert coord.data.appliances["kettle"].is_running is False

        # Kettle turns ON (+2.0 kW on mains -> 2.6 kW = 2600 W; residual = 2100 W)
        hass.states.async_set("sensor.home_mains_power", "2.6", {"unit_of_measurement": "kW"})
        await hass.async_block_till_done()
        assert coord.data.appliances["kettle"].is_running is True
        assert coord.data.appliances["kettle"].attributed_power_w >= 1800.0

        # Kettle turns OFF (back to 0.6 kW) -> fires hass_nilm_cycle_finished
        hass.states.async_set("sensor.home_mains_power", "0.6", {"unit_of_measurement": "kW"})
        await hass.async_block_till_done()
        assert coord.data.appliances["kettle"].is_running is False
        assert len(finished_events) == 1
        assert finished_events[0]["appliance_id"] == "kettle"

        # Diagnostics check
        diag = await async_get_config_entry_diagnostics(hass, entry)
        assert "kettle" in diag["profiles"]
        assert diag["entry"]["unique_id"] == "**REDACTED**"

        # Add a second appliance dynamically via admin service
        await hass.services.async_call(
            DOMAIN,
            "upsert_appliance",
            {
                "config_entry_id": entry.entry_id,
                "name": "Bosch Oven",
                "archetype": "cycling",
                "min_power_w": 1900,
                "max_power_w": 2500,
                "min_running_energy_kwh": 0.005,
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        coord = hass.data[DOMAIN][entry.entry_id]
        assert coord.engine.profiles["bosch_oven"].min_running_energy_kwh == 0.005
        oven_identifier = (DOMAIN, f"{entry.entry_id}_bosch_oven")
        assert dev_reg.async_get_device_by_identifier(oven_identifier, entry.entry_id) is not None

        # Remove it via admin service
        await hass.services.async_call(
            DOMAIN,
            "remove_appliance",
            {
                "config_entry_id": entry.entry_id,
                "appliance_id": "bosch_oven",
            },
            blocking=True,
        )
        await hass.async_block_till_done()
        coord = hass.data[DOMAIN][entry.entry_id]
        assert "bosch_oven" not in coord.engine.profiles
        assert dev_reg.async_get_device_by_identifier(oven_identifier, entry.entry_id) is None
        assert "device_registry.async_get_device`" not in caplog.text

        assert hass.services.has_service(DOMAIN, "replay_line")

        # Clean unload removes services when last entry unloads
        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.NOT_LOADED
        assert not hass.services.has_service(DOMAIN, "scan_recorder")
        assert not hass.services.has_service(DOMAIN, "replay_line")
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
@pytest.mark.parametrize("unload_first", [False, True], ids=["shutdown", "unload"])
async def test_ha_running_cycle_survives_fresh_instance(tmp_path: Path, unload_first: bool) -> None:
    """Keep the original start and cumulative energy across a disk-backed restart."""
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parent.parent / "custom_components"
    )
    sensor_id = "sensor.fridge_circuit"
    watts = {"unit_of_measurement": "W"}

    async def start_ha(initial_power: str) -> HomeAssistant:
        hass = HomeAssistant(str(tmp_path))
        hass.config.skip_pip = True
        loader.async_setup(hass)
        hass.states.async_set(sensor_id, initial_power, watts)
        await bootstrap.async_from_config_dict({}, hass)
        await hass.async_start()
        await hass.async_block_till_done()
        return hass

    hass = await start_ha("120")
    try:
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="Fridge circuit",
            data={
                CONF_PARENT_POWER_ENTITY: sensor_id,
                CONF_SKEW_HOLD_S: 0.0,
                CONF_MEDIAN_WINDOW: 1,
            },
            options={
                CONF_APPLIANCES: [
                    {
                        CONF_APPLIANCE_ID: "fridge",
                        CONF_APPLIANCE_NAME: "Fridge",
                        CONF_ARCHETYPE: "step",
                        CONF_MIN_POWER_W: 35.0,
                        CONF_MAX_POWER_W: 80.0,
                        CONF_EDGE_TOLERANCE_W: 20.0,
                        CONF_MIN_ON_S: 0.0,
                        CONF_MIN_CYCLE_ENERGY_KWH: 0.0,
                    }
                ]
            },
            source="user",
            unique_id=sensor_id,
            discovery_keys={},
            subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        coord = hass.data[DOMAIN][entry.entry_id]
        coord.engine.restore_appliance_energy("fridge", 2.0)
        hass.states.async_set(sensor_id, "170", watts)
        await hass.async_block_till_done()
        assert coord.data.appliances["fridge"].is_running
        started = coord.data.timestamp.isoformat()
        if unload_first:
            assert await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await hass.async_stop()

    snapshot = tmp_path / ".storage" / f"{DOMAIN}.runtime.{entry.entry_id}"
    assert (
        json.loads(snapshot.read_text())["data"]["appliances"]["fridge"]["state"]["_start_ts"]
        == started
    )

    restarted = await start_ha("170")
    try:
        coord = restarted.data[DOMAIN][entry.entry_id]
        assert coord.data.appliances["fridge"].is_running
        assert coord.data.appliances["fridge"].total_energy_kwh == pytest.approx(2.0, abs=0.005)

        finished = []

        @callback
        def on_cycle(event: Event) -> None:
            finished.append(event.data)

        restarted.bus.async_listen(EVENT_CYCLE_FINISHED, on_cycle)
        restarted.states.async_set(sensor_id, "120", watts)
        await restarted.async_block_till_done()
        assert not coord.data.appliances["fridge"].is_running
        assert coord.data.appliances["fridge"].total_energy_kwh == pytest.approx(2.0, abs=0.005)
        assert len(finished) == 1
        assert finished[0]["start_time"] == started
    finally:
        await restarted.async_stop()


@pytest.mark.asyncio
async def test_ha_known_switched_load_is_subtracted(tmp_path: Path) -> None:
    """A light controlled by HA, listed in known_loads_json, leaves the residual untouched."""
    from custom_components.hass_nilm.const import CONF_KNOWN_LOADS_JSON

    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parent.parent / "custom_components"
    )
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    await bootstrap.async_from_config_dict({}, hass)
    await hass.async_start()
    try:
        hass.states.async_set("sensor.p07_power", "150", {"unit_of_measurement": "W"})
        hass.states.async_set("switch.garage_light", "off")
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="P07",
            data={
                CONF_LINE_NAME: "P07",
                CONF_PARENT_POWER_ENTITY: "sensor.p07_power",
                CONF_SKEW_HOLD_S: 0.0,
                CONF_MEDIAN_WINDOW: 1,
                CONF_KNOWN_LOADS_JSON: '[{"entity_id": "switch.garage_light", "power_w": 110}]',
            },
            options={},
            source="user",
            unique_id="sensor.p07_power_p07",
            discovery_keys={},
            subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        coord = hass.data[DOMAIN][entry.entry_id]
        assert coord.data.filtered_residual_w == 150.0

        hass.states.async_set("switch.garage_light", "on")
        hass.states.async_set("sensor.p07_power", "262", {"unit_of_measurement": "W"})
        await hass.async_block_till_done()
        assert coord.data.submeters_power_w == 110.0
        assert coord.data.filtered_residual_w == 152.0

        hass.states.async_set("switch.garage_light", "unavailable")
        await hass.async_block_till_done()
        assert coord.data.submeters_power_w == 0.0

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_ha_silent_submeter_uses_energy_counter(tmp_path: Path) -> None:
    """A child stuck at 6 W while its energy counter climbs is flagged and corrected."""
    from datetime import timedelta

    from homeassistant.util import dt as dt_util

    from custom_components.hass_nilm.engine import LineSample, SubmeterReading

    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parent.parent / "custom_components"
    )
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    await bootstrap.async_from_config_dict({}, hass)
    await hass.async_start()
    try:
        hass.states.async_set("sensor.id1_power", "2500", {"unit_of_measurement": "W"})
        hass.states.async_set("sensor.hob_power", "6", {"unit_of_measurement": "W"})
        hass.states.async_set("sensor.hob_energy", "1247.19", {"unit_of_measurement": "kWh"})
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="ID1",
            data={
                CONF_LINE_NAME: "ID1",
                CONF_PARENT_POWER_ENTITY: "sensor.id1_power",
                CONF_SUBMETER_ENTITIES: ["sensor.hob_power"],
                CONF_SKEW_HOLD_S: 0.0,
                CONF_MEDIAN_WINDOW: 1,
            },
            options={},
            source="user",
            unique_id="sensor.id1_power_id1",
            discovery_keys={},
            subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        coord = hass.data[DOMAIN][entry.entry_id]
        assert coord.submeter_energy_ids == {"sensor.hob_power": "sensor.hob_energy"}

        # Drive the engine through 12 minutes of a silent child (timestamps are synthetic).
        t0 = dt_util.utcnow()
        frame = None
        kwh = 1247.19
        for s in range(0, 720, 30):
            sample = LineSample(
                timestamp=t0 + timedelta(seconds=s),
                parent_power_w=2500.0,
                submeters=(SubmeterReading("sensor.hob_power", 6.0, None, round(kwh, 2)),),
            )
            frame = coord.engine.process_sample(sample)
            kwh += 2300 * 30 / 3_600_000
        assert frame is not None
        assert frame.silent_submeters == ("sensor.hob_power",)
        assert frame.submeters_power_w > 2000
        assert frame.imbalance_w < 500

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        await hass.async_stop()


@pytest.mark.asyncio
async def test_ha_virtual_meter_sensor_tracks_unmetered_residual(tmp_path: Path) -> None:
    """A parent line with a sole unmetered circuit exposes its virtual power sensor."""
    from custom_components.hass_nilm.const import CONF_SUBMETER_ENTITIES, CONF_VIRTUAL_METER_NAME

    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parent.parent / "custom_components"
    )
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    await bootstrap.async_from_config_dict({}, hass)
    await hass.async_start()
    try:
        hass.states.async_set("sensor.id2_power", "240", {"unit_of_measurement": "W"})
        hass.states.async_set("sensor.p03_power", "150", {"unit_of_measurement": "W"})
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="ID2",
            data={
                CONF_LINE_NAME: "ID2",
                CONF_PARENT_POWER_ENTITY: "sensor.id2_power",
            },
            options={
                CONF_SUBMETER_ENTITIES: ["sensor.p03_power"],
                CONF_VIRTUAL_METER_NAME: "P11 - Barrera parking",
                CONF_SKEW_HOLD_S: 0.0,
                CONF_MEDIAN_WINDOW: 1,
            },
            source="user",
            unique_id="sensor.id2_power_virtual",
            discovery_keys={},
            subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED

        state = hass.states.get("sensor.id2_p11_barrera_parking")
        assert state is not None
        assert float(state.state) == pytest.approx(90.0)
        assert state.attributes["virtual_meter"] is True

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()
    finally:
        await hass.async_stop()
