"""Verify the diagram websocket commands and persistence in Home Assistant."""

import asyncio
import importlib.util
from pathlib import Path
from unittest.mock import Mock

import pytest

if importlib.util.find_spec("homeassistant") is None:
    pytest.skip("homeassistant package not installed", allow_module_level=True)

from homeassistant import bootstrap, config_entries, loader
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er

from custom_components.hass_nilm.const import DOMAIN
from custom_components.hass_nilm.diagram import (
    DiagramStore,
    register_diagram_commands,
    websocket_get,
    websocket_propose,
    websocket_recommend,
    websocket_save,
)
from custom_components.hass_nilm.engine.electrical import Diagram, Node


async def test_diagram_websocket_commands(tmp_path: Path) -> None:
    hass = HomeAssistant(str(tmp_path))
    loader.async_setup(hass)
    hass.config_entries = config_entries.ConfigEntries(hass, {})
    assert await bootstrap.async_load_base_functionality(hass)
    await hass.async_start()
    profile = {"appliance_id": "oven", "name": "Oven", "min_power_w": 700, "max_power_w": 2200}
    entry = ConfigEntry(
        entry_id="test_line",
        version=1,
        minor_version=1,
        domain=DOMAIN,
        title="P09 cooking",
        data={"parent_power_entity": "sensor.p09"},
        options={"appliances": [profile]},
        source="user",
        unique_id="sensor.p09",
        discovery_keys={},
        subentries_data=None,
    )
    hass.config_entries._entries[entry.entry_id] = entry
    registry = er.async_get(hass)
    meter = registry.async_get_or_create("sensor", "zha", "p09", suggested_object_id="p09")
    assert meter.entity_id == "sensor.p09"
    hass.states.async_set(meter.entity_id, "172", {"unit_of_measurement": "W"})
    reference = registry.async_get_or_create(
        "sensor", DOMAIN, f"{entry.entry_id}_oven_reference_confirmation"
    )
    running = registry.async_get_or_create(
        "binary_sensor", DOMAIN, f"{entry.entry_id}_oven_running"
    )
    hass.data[DOMAIN] = {
        entry.entry_id: Mock(
            self_check=Mock(
                data={
                    "appliances": {
                        "oven": {"confirmation_pct": 40, "confirmed": 2, "not_confirmed": 3},
                    }
                }
            ),
            patterns=Mock(appliance_stats=Mock(return_value=None)),
        ),
    }

    register_diagram_commands(hass)
    commands = {
        "get": websocket_get,
        "save": websocket_save,
        "propose": websocket_propose,
        "recommend": websocket_recommend,
    }

    async def call(action: str, **fields) -> Mock:
        connection = Mock()
        connection.user.is_admin = True
        completed = asyncio.Event()
        connection.send_result.side_effect = lambda *_: completed.set()
        connection.send_error.side_effect = lambda *_: completed.set()
        message = {"id": 1, "type": f"{DOMAIN}/diagram/{action}", **fields}
        handler, schema = hass.data[websocket_api.DOMAIN][message["type"]]
        assert handler is commands[action]
        handler(hass, connection, schema(message) if callable(schema) else message)
        await asyncio.wait_for(completed.wait(), 3)
        return connection

    try:
        user = Mock()
        user.user.is_admin = False
        for action, handler in commands.items():
            with pytest.raises(Unauthorized):
                handler(hass, user, {"id": 1, "type": f"{DOMAIN}/diagram/{action}"})

        connection = await call("get")
        _, snapshot = connection.send_result.call_args.args
        assert snapshot["revision"] == 0
        [option] = snapshot["lines"][0]["profiles"]
        assert option["confirmation"] == 40
        assert option["reference_entity"] == reference.entity_id
        assert option["running_entity"] == running.entity_id
        assert snapshot["meters"][0]["technology"] == "zigbee"

        connection = await call("propose")
        _, result = connection.send_result.call_args.args
        diagram = result["diagram"]
        assert diagram["nodes"][1]["type"] == "oven"
        assert diagram["meters"][0]["entity_id"] == meter.entity_id
        assert result["warnings"] == []

        await call("save", diagram=diagram, validate_only=True)
        connection = await call("get")
        assert connection.send_result.call_args.args[1]["revision"] == 0

        left, right = await asyncio.gather(
            call("save", diagram=diagram, revision=0), call("save", diagram=diagram, revision=0)
        )
        ok, stale = (left, right) if left.send_result.called else (right, left)
        ok.send_result.assert_called_once_with(1, {"revision": 1})
        stale.send_error.assert_called_once_with(1, "invalid_diagram", "stale_revision")
        persisted, revision = await DiagramStore(hass).async_get()
        assert revision == 1
        assert persisted == Diagram.from_dict(diagram)

        connection = await call("recommend")
        _, result = connection.send_result.call_args.args
        [advice] = result["suggestions"]
        assert advice["triggers"] == ["low_confirmation", "few_cycles"]
        assert advice["existing"][0]["entity_id"] == meter.entity_id
        connection = await call(
            "recommend",
            diagram=Diagram((Node("other", "load", "Other"),)).as_dict(),
            node_id="other",
        )
        assert connection.send_result.call_args.args[1]["advice"]["reason"] == "own_lead"
    finally:
        await hass.async_stop(force=True)
