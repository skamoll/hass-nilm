"""Pattern learning end to end in a real Home Assistant core: Repairs ask, user names."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from unittest.mock import Mock
from urllib.parse import urljoin

import pytest

if importlib.util.find_spec("homeassistant") is None:
    pytest.skip("homeassistant package not installed", allow_module_level=True)

from aiohttp import ClientSession
from homeassistant import bootstrap, loader
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.components.repairs import repairs_flow_manager
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import Unauthorized
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.setup import async_setup_component

from custom_components.hass_nilm.const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCE_NAME,
    CONF_APPLIANCES,
    CONF_ARCHETYPE,
    CONF_LEARN_PATTERNS,
    CONF_LINE_NAME,
    CONF_MAX_POWER_W,
    CONF_MIN_POWER_W,
    CONF_PARENT_POWER_ENTITY,
    CONF_PROGRAMS,
    DOMAIN,
)
from custom_components.hass_nilm.discovery_manager import issue_id_for
from custom_components.hass_nilm.panel import websocket_catalog


def _cand(cid: str, power: float, dur: float, per_day: float, hint: str) -> dict:
    return {
        "candidate_id": cid,
        "events": int(per_day * 20),
        "days_seen": 20,
        "events_per_day": per_day,
        "power_w": power,
        "power_range_w": [power * 0.92, power * 1.08],
        "duration_min": dur,
        "duration_range_min": [dur * 0.9, dur * 1.1],
        "energy_kwh_per_event": power * dur / 60000,
        "energy_kwh_per_day": power * dur / 60000 * per_day,
        "period_min": 1440 / per_day,
        "period_cv": 0.05,
        "periodic": True,
        "hours_profile": [1] * 24,
        "hint": hint,
        "first_seen": "2026-11-01T00:00:00+00:00",
        "last_seen": "2026-11-26T00:00:00+00:00",
        "examples": [],
    }


@pytest.mark.asyncio
async def test_new_pattern_is_asked_named_and_becomes_a_detector(
    tmp_path: Path, unused_tcp_port: int
) -> None:
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).resolve().parent.parent / "custom_components"
    )
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    await bootstrap.async_from_config_dict(
        {"frontend": {}, "http": {"server_host": "127.0.0.1", "server_port": unused_tcp_port}},
        hass,
    )
    await hass.async_start()
    assert await async_setup_component(hass, "repairs", {})

    try:
        hass.states.async_set("sensor.p03_power", "50", {"unit_of_measurement": "W"})
        entry = ConfigEntry(
            version=1,
            minor_version=1,
            domain=DOMAIN,
            title="P03 Potencia Bajo",
            data={
                CONF_LINE_NAME: "P03 Potencia Bajo",
                CONF_PARENT_POWER_ENTITY: "sensor.p03_power",
            },
            options={
                CONF_APPLIANCES: [
                    {
                        CONF_APPLIANCE_ID: "hervidor",
                        CONF_APPLIANCE_NAME: "Hervidor",
                        CONF_ARCHETYPE: "step",
                        CONF_MIN_POWER_W: 1700.0,
                        CONF_MAX_POWER_W: 2300.0,
                        CONF_PROGRAMS: [{"name": "Boil", "expected_energy_kwh": 0.1}],
                    }
                ]
            },
            source="user",
            unique_id="sensor.p03_power_p03",
            discovery_keys={},
            subentries_data=None,
        )
        await hass.config_entries.async_add(entry)
        await hass.async_block_till_done()
        assert entry.state is ConfigEntryState.LOADED
        panel = hass.data[DATA_PANELS]["hass-nilm"]
        assert panel.require_admin
        module_url = panel.config["_panel_custom"]["module_url"]
        async with (
            ClientSession() as client,
            client.get(f"http://127.0.0.1:{unused_tcp_port}{module_url}") as response,
        ):
            assert response.status == 200
            assert "hass-nilm-catalog" in await response.text()
            async with client.get(urljoin(str(response.url), "diagram.js")) as bundle:
                assert bundle.status == 200
                assert "hass-nilm-electrical-diagram" in await bundle.text()

        manager = hass.data[DOMAIN][entry.entry_id].patterns
        freezer = _cand("p70w_d16m", 70.0, 16.0, 38.0, "frío: compresor de nevera o congelador")
        lamp = _cand("p34w_d84m", 34.0, 84.0, 2.2, "carga pequeña y larga")
        kettle = _cand("p2000w_d3m", 2000.0, 3.0, 2.0, "calor rápido")
        summary = manager.process_candidates([freezer, lamp, kettle])
        assert sorted(summary["new"]) == ["p34w_d84m", "p70w_d16m"]
        assert summary["known"] == ["p2000w_d3m"]  # already explained by "Hervidor"

        reg = ir.async_get(hass)
        freezer_issue = issue_id_for(entry.entry_id, "p70w_d16m")
        lamp_issue = issue_id_for(entry.entry_id, "p34w_d84m")
        assert reg.async_get_issue(DOMAIN, freezer_issue) is not None
        assert reg.async_get_issue(DOMAIN, lamp_issue) is not None
        assert reg.async_get_issue(DOMAIN, issue_id_for(entry.entry_id, "p2000w_d3m")) is None
        issue = reg.async_get_issue(DOMAIN, freezer_issue)
        assert issue.is_fixable and issue.translation_placeholders["power"] == "70"

        # Learning off for this line: no questions and no daily run; back on, they return.
        for learn in (False, True):
            hass.config_entries.async_update_entry(
                entry, options={**entry.options, CONF_LEARN_PATTERNS: learn}
            )
            await hass.async_block_till_done()
            manager = hass.data[DOMAIN][entry.entry_id].patterns
            assert (reg.async_get_issue(DOMAIN, freezer_issue) is not None) is learn
            assert (reg.async_get_issue(DOMAIN, lamp_issue) is not None) is learn
            assert bool(manager._unsubs) is learn
            assert manager.data["patterns"]["p70w_d16m"]["status"] == "pending"
            assert hass.data[DOMAIN][entry.entry_id].engine.profiles  # still measuring

        # Same load seen again next day with slightly different stats: not re-asked.
        again = manager.process_candidates(
            [dict(freezer, power_w=72.0, duration_min=15.5), lamp, kettle]
        )
        assert again["new"] == [] and again["updated"] == ["p70w_d16m", "p34w_d84m", "p2000w_d3m"]
        assert again["retired"] == []

        # The question carries time clues the user can recognise.
        ph = reg.async_get_issue(DOMAIN, freezer_issue).translation_placeholders
        assert ph["hours"].count("h") == 3 and ph["coincide"] == "—"

        # The user answers in Repairs: "Congelador".
        flows = repairs_flow_manager(hass)
        res = await flows.async_init(DOMAIN, context={"issue_id": freezer_issue})
        assert res["type"] is FlowResultType.MENU
        res = await flows.async_configure(res["flow_id"], {"next_step_id": "name_it"})
        assert res["type"] is FlowResultType.FORM
        res = await flows.async_configure(res["flow_id"], {"name": "Congelador"})
        assert res["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

        assert reg.async_get_issue(DOMAIN, freezer_issue) is None
        apps = {a[CONF_APPLIANCE_ID]: a for a in entry.options[CONF_APPLIANCES]}
        assert "congelador" in apps
        assert apps["congelador"][CONF_MIN_POWER_W] < 70 < apps["congelador"][CONF_MAX_POWER_W]
        assert apps["congelador"]["learned_from"] == "p70w_d16m"
        coord = hass.data[DOMAIN][entry.entry_id]
        assert "congelador" in coord.engine.profiles  # entry reloaded with the new detector
        assert coord.patterns.data["patterns"]["p70w_d16m"]["status"] == "named"
        non_admin = Mock()
        non_admin.user.is_admin = False
        message = {"id": 1, "type": "hass_nilm/catalog"}
        with pytest.raises(Unauthorized):
            websocket_catalog(hass, non_admin, message)
        admin = Mock()
        admin.user.is_admin = True
        websocket_catalog(hass, admin, message)
        response_id, snapshot = admin.send_result.call_args.args
        assert response_id == 1
        [line] = snapshot["lines"]
        assert line["parent"] == "sensor.p03_power"
        assert {item["id"] for item in line["profiles"]} == {"hervidor", "congelador"}
        detected = next(item for item in line["profiles"] if item["id"] == "congelador")
        assert detected["observed"]["power"][1] == 72.0
        assert detected["power_entity"].startswith("sensor.")
        [pending] = line["pending"]
        assert pending["id"] == "p34w_d84m"

        # And ignores the other one.
        res = await flows.async_init(DOMAIN, context={"issue_id": lamp_issue})
        res = await flows.async_configure(res["flow_id"], {"next_step_id": "ignore"})
        assert res["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert reg.async_get_issue(DOMAIN, lamp_issue) is None
        assert coord.patterns.data["patterns"]["p34w_d84m"]["status"] == "ignored"
        assert len(entry.options[CONF_APPLIANCES]) == 2  # ignoring creates nothing

        # A load that stops appearing (e.g. now removed by a sub-meter) is retired,
        # and its question disappears without the user doing anything.
        mgr = hass.data[DOMAIN][entry.entry_id].patterns
        server = _cand("p211w_d96m", 211.0, 96.0, 2.4, "sin pista clara")
        mgr.process_candidates([server])
        server_issue = issue_id_for(entry.entry_id, "p211w_d96m")
        assert reg.async_get_issue(DOMAIN, server_issue) is not None
        gone = mgr.process_candidates([])
        assert gone["retired"] == ["p211w_d96m"]
        assert reg.async_get_issue(DOMAIN, server_issue) is None
        assert "p211w_d96m" not in mgr.data["patterns"]

        # A detector added by hand closes the matching question on the next load.
        fryer = _cand("p1500w_d5m", 1500.0, 4.7, 1.0, "calor rápido")
        mgr.process_candidates([fryer])
        fryer_issue = issue_id_for(entry.entry_id, "p1500w_d5m")
        assert reg.async_get_issue(DOMAIN, fryer_issue) is not None
        hass.config_entries.async_update_entry(
            entry,
            options={
                **entry.options,
                CONF_APPLIANCES: [
                    *entry.options[CONF_APPLIANCES],
                    {
                        CONF_APPLIANCE_ID: "freidora",
                        CONF_APPLIANCE_NAME: "Freidora",
                        CONF_ARCHETYPE: "step",
                        CONF_MIN_POWER_W: 1150.0,
                        CONF_MAX_POWER_W: 1650.0,  # covers the 1500 W pattern
                    },
                ],
            },
        )
        await hass.async_block_till_done()
        mgr = hass.data[DOMAIN][entry.entry_id].patterns
        assert mgr.data["patterns"]["p1500w_d5m"]["status"] == "known"
        assert reg.async_get_issue(DOMAIN, fryer_issue) is None

        # Inspect a discovered fingerprint and edit a legacy profile in place.
        options = hass.config_entries.options
        result = await options.async_init(entry.entry_id)
        flow_id = result["flow_id"]
        result = await options.async_configure(flow_id, {"next_step_id": "appliances"})
        assert result["step_id"] == "appliances"
        result = await options.async_configure(flow_id, {"appliance_id": "congelador"})
        assert result["step_id"] == "appliance_observed"
        details = result["description_placeholders"]
        assert details["parent"] == "sensor.p03_power"
        assert details["children"] == "—"
        assert "◆" in details["power"]
        assert "15.5" in details["duration"]
        await options.async_configure(flow_id, {"next_step_id": "appliances"})
        await options.async_configure(flow_id, {"appliance_id": "hervidor"})
        result = await options.async_configure(flow_id, {"next_step_id": "edit_appliance"})
        assert result["step_id"] == "edit_appliance"
        entities = er.async_get(hass)
        unique_id = f"{entry.entry_id}_hervidor_energy"
        energy_entity = entities.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert energy_entity is not None
        result = await options.async_configure(
            flow_id,
            {
                "name": "Kettle",
                "min_power_w": 1700,
                "max_power_w": 2300,
                "min_running_energy_kwh": 0.005,
            },
        )
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        app = next(a for a in entry.options[CONF_APPLIANCES] if a[CONF_APPLIANCE_ID] == "hervidor")
        assert app[CONF_APPLIANCE_NAME] == "Kettle"
        assert app["min_running_energy_kwh"] == 0.005
        assert app[CONF_PROGRAMS] == [{"name": "Boil", "expected_energy_kwh": 0.1}]
        assert entities.async_get_entity_id("sensor", DOMAIN, unique_id) == energy_entity

        # Deleting through the catalog requires explicit confirmation.
        result = await options.async_init(entry.entry_id)
        flow_id = result["flow_id"]
        await options.async_configure(flow_id, {"next_step_id": "appliances"})
        await options.async_configure(flow_id, {"appliance_id": "hervidor"})
        result = await options.async_configure(flow_id, {"next_step_id": "delete_appliance"})
        assert result["step_id"] == "delete_appliance"
        result = await options.async_configure(flow_id, {"confirm": False})
        assert result["type"] is FlowResultType.FORM
        assert app in entry.options[CONF_APPLIANCES]
        result = await options.async_configure(flow_id, {"confirm": True})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()
        assert "hervidor" not in hass.data[DOMAIN][entry.entry_id].engine.profiles

        # Two duration clusters can be joined before naming either one.
        mgr = hass.data[DOMAIN][entry.entry_id].patterns
        short = _cand("p213w_d27m", 213.0, 27.0, 1.0, "short run")
        long = _cand("p229w_d121m", 229.0, 121.0, 1.0, "long run")
        mgr.process_candidates([short, long])
        short_issue = issue_id_for(entry.entry_id, short["candidate_id"])
        long_issue = issue_id_for(entry.entry_id, long["candidate_id"])
        result = await flows.async_init(DOMAIN, context={"issue_id": short_issue})
        assert "merge" in result["menu_options"]
        merge_flow = result["flow_id"]
        result = await flows.async_configure(merge_flow, {"next_step_id": "merge"})
        assert result["type"] is FlowResultType.FORM
        target = f"pattern:{long['candidate_id']}"
        result = await flows.async_configure(merge_flow, {"target": target})
        assert result["errors"] == {"name": "name_required"}
        result = await flows.async_configure(merge_flow, {"target": target, "name": "TV"})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

        mgr = hass.data[DOMAIN][entry.entry_id].patterns
        assert reg.async_get_issue(DOMAIN, short_issue) is None
        assert reg.async_get_issue(DOMAIN, long_issue) is None
        assert mgr.data["patterns"][short["candidate_id"]]["status"] == "merged"
        assert mgr.data["patterns"][long["candidate_id"]]["status"] == "named"
        tv = next(a for a in entry.options[CONF_APPLIANCES] if a[CONF_APPLIANCE_ID] == "tv")
        assert tv["merged_patterns"] == [short["candidate_id"]]
        assert tv["min_cycle_energy_kwh"] < short["energy_kwh_per_event"]
        unique_id = f"{entry.entry_id}_tv_energy"
        tv_entity = entities.async_get_entity_id("sensor", DOMAIN, unique_id)
        assert tv_entity is not None

        # A later compatible pattern extends the same detector without replacing its entities.
        higher = _cand("p330w_d8m", 330.0, 8.0, 1.0, "higher power")
        mgr.process_candidates([higher])
        assert set(mgr.merge_targets(higher["candidate_id"])) == {"profile:tv"}
        issue = issue_id_for(entry.entry_id, higher["candidate_id"])
        result = await flows.async_init(DOMAIN, context={"issue_id": issue})
        merge_flow = result["flow_id"]
        await flows.async_configure(merge_flow, {"next_step_id": "merge"})
        result = await flows.async_configure(merge_flow, {"target": "profile:tv"})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        await hass.async_block_till_done()

        profile = next(a for a in entry.options[CONF_APPLIANCES] if a[CONF_APPLIANCE_ID] == "tv")
        assert profile[CONF_APPLIANCE_NAME] == "TV"
        assert profile[CONF_MAX_POWER_W] > tv[CONF_MAX_POWER_W]
        assert profile["merged_patterns"] == [short["candidate_id"], higher["candidate_id"]]
        assert entities.async_get_entity_id("sensor", DOMAIN, unique_id) == tv_entity
        assert reg.async_get_issue(DOMAIN, issue) is None
    finally:
        await hass.async_stop(force=True)
