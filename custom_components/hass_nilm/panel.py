"""Home Assistant sidebar catalog for appliance profiles and observed fingerprints."""

from pathlib import Path
from typing import Any

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCE_NAME,
    CONF_APPLIANCES,
    CONF_ARCHETYPE,
    CONF_LINE_NAME,
    CONF_MAX_POWER_W,
    CONF_MIN_POWER_W,
    CONF_PARENT_POWER_ENTITY,
    CONF_SUBMETER_ENTITIES,
    DOMAIN,
)
from .diagram import register_diagram_commands

ASSET_URL = "/hass_nilm_frontend"


async def async_setup_panel(hass: HomeAssistant) -> None:
    """Register local assets and an administrator-only panel and data endpoint."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(ASSET_URL, str(Path(__file__).parent / "frontend"), False)]
    )
    websocket_api.async_register_command(hass, websocket_catalog)
    register_diagram_commands(hass)
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path="hass-nilm",
        webcomponent_name="hass-nilm-catalog",
        sidebar_title=(
            "Electrodomésticos" if hass.config.language.split("-")[0] == "es" else "Appliances"
        ),
        sidebar_icon="mdi:chart-bell-curve-cumulative",
        module_url=f"{ASSET_URL}/catalog.js",
        require_admin=True,
    )


def _observed(stats: dict[str, Any] | None) -> dict[str, Any] | None:
    if not stats:
        return None
    power = stats.get("power_range_w")
    duration = stats.get("duration_range_min")
    if not power or not duration or "power_w" not in stats or "duration_min" not in stats:
        return None
    return {
        "power": [power[0], stats["power_w"], power[1]],
        "duration": [duration[0], stats["duration_min"], duration[1]],
        "events": stats.get("events"),
        "energy_wh": (
            round(stats["energy_kwh_per_event"] * 1000, 1)
            if stats.get("energy_kwh_per_event") is not None
            else None
        ),
    }


@callback
def catalog_snapshot(hass: HomeAssistant) -> dict[str, Any]:
    """Read persisted profiles and the current learned observations."""
    registry = er.async_get(hass)
    coordinators = hass.data.get(DOMAIN, {})
    lines = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        merged = {**entry.data, **entry.options}
        coordinator = coordinators.get(entry.entry_id)
        discovery = coordinator.patterns if coordinator else None
        profiles = []
        for profile in entry.options.get(CONF_APPLIANCES, []):
            appliance_id = profile[CONF_APPLIANCE_ID]
            prefix = f"{entry.entry_id}_{appliance_id}"
            profiles.append(
                {
                    "id": appliance_id,
                    "name": profile[CONF_APPLIANCE_NAME],
                    "archetype": profile.get(CONF_ARCHETYPE, "step"),
                    "range_w": [profile[CONF_MIN_POWER_W], profile[CONF_MAX_POWER_W]],
                    "observed": _observed(
                        discovery.appliance_stats(profile) if discovery else None
                    ),
                    "power_entity": registry.async_get_entity_id(
                        "sensor", DOMAIN, f"{prefix}_power"
                    ),
                    "running_entity": registry.async_get_entity_id(
                        "binary_sensor", DOMAIN, f"{prefix}_running"
                    ),
                    "last_cycle_entity": registry.async_get_entity_id(
                        "sensor", DOMAIN, f"{prefix}_last_cycle"
                    ),
                }
            )
        pending = []
        if discovery is not None:
            for pattern_id, pattern in discovery.as_dict()["patterns"].items():
                if pattern["status"] == "pending":
                    observed = _observed(pattern["stats"])
                    if observed is not None:
                        pending.append({"id": pattern_id, "observed": observed})
        lines.append(
            {
                "id": entry.entry_id,
                "name": merged.get(CONF_LINE_NAME, entry.title),
                "parent": merged.get(CONF_PARENT_POWER_ENTITY),
                "children": merged.get(CONF_SUBMETER_ENTITIES, []),
                "profiles": profiles,
                "pending": pending,
            }
        )
    return {"lines": lines}


@websocket_api.websocket_command({"type": f"{DOMAIN}/catalog"})
@websocket_api.require_admin
@callback
def websocket_catalog(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, message: dict[str, Any]
) -> None:
    """Return the current catalog without modifying profiles or discovery."""
    connection.send_result(message["id"], catalog_snapshot(hass))
