"""Home Assistant storage and websocket API for the electrical diagram."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from .const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCE_NAME,
    CONF_APPLIANCES,
    CONF_DEDICATED_METER,
    CONF_KNOWN_LOADS,
    CONF_KNOWN_LOADS_JSON,
    CONF_LINE_NAME,
    CONF_MAX_POWER_W,
    CONF_MIN_POWER_W,
    CONF_PARENT_POWER_ENTITY,
    CONF_SKEW_HOLD_S,
    CONF_SUBMETER_ENTITIES,
    CONF_UPSTREAM_POWER_ENTITY,
    CONF_VIRTUAL_METER_NAME,
    DEFAULT_SKEW_HOLD_S,
    DOMAIN,
)
from .engine.electrical import (
    Diagram,
    DiagramAnalysis,
    ProfileEvidence,
    ProfileLink,
    infer_technology,
)
from .engine.electrical_proposal import (
    ConfiguredLine,
    ConfiguredProfile,
    MeterSource,
    propose_diagram,
)
from .engine.known_loads import parse_known_loads

_STORE_KEY = f"{DOMAIN}.electrical_diagram"


class DiagramStore:
    """Share one installation diagram and serialize edits across panel sessions."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._store: Store[dict[str, Any]] = Store(hass, 1, _STORE_KEY, atomic_writes=True)
        self._lock = asyncio.Lock()
        self._diagram: Diagram | None = None
        self._revision = 0

    async def _async_load(self) -> None:
        if self._diagram is not None:
            return
        saved = await self._store.async_load()
        if saved is not None:
            self._diagram = Diagram.from_dict(saved["diagram"])
            self._revision = saved["revision"]
        else:
            self._diagram = Diagram()

    async def async_get(self) -> tuple[Diagram, int]:
        async with self._lock:
            await self._async_load()
            assert self._diagram is not None
            return self._diagram, self._revision

    async def async_save(self, diagram: Diagram, revision: int) -> int:
        async with self._lock:
            await self._async_load()
            if revision != self._revision:
                raise ValueError("stale_revision")
            next_revision = revision + 1
            await self._store.async_save({"revision": next_revision, "diagram": diagram.as_dict()})
            self._diagram = diagram
            self._revision = next_revision
            return next_revision


def _entity_sources(
    hass: HomeAssistant, entities: set[str]
) -> tuple[dict[str, str], dict[str, MeterSource]]:
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    names = {}
    sources = {}
    for entity_id in entities:
        state = hass.states.get(entity_id)
        entry = registry.async_get(entity_id)
        name = (entry.name or entry.original_name if entry else None) or (
            state.name if state is not None else entity_id
        )
        device = devices.async_get(entry.device_id) if entry and entry.device_id else None
        identifiers = (
            (f"{domain}:{identifier}" for domain, identifier in device.identifiers)
            if device
            else ()
        )
        technology = infer_technology(entry.platform if entry else "", identifiers)
        description = " ".join(
            item
            for item in (name, device.model if device else None, device.name if device else None)
            if item
        ).lower()
        smart_plug = any(token in description for token in ("plug", "enchufe", "socket", "prise"))
        names[entity_id] = name
        sources[entity_id] = MeterSource(name, technology, smart_plug)
    return names, sources


@callback
def _configuration(
    hass: HomeAssistant,
) -> tuple[list[ConfiguredLine], dict[ProfileLink, ProfileEvidence], dict[str, Any]]:
    registry = er.async_get(hass)
    coordinators = hass.data.get(DOMAIN, {})
    lines = []
    evidence = {}
    options = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        merged = {**entry.data, **entry.options}
        meter = merged.get(CONF_PARENT_POWER_ENTITY)
        if not meter:
            continue
        name = merged.get(CONF_LINE_NAME) or entry.title
        coordinator = coordinators.get(entry.entry_id)
        check = getattr(coordinator, "self_check", None)
        results = check.data["appliances"] if check and check.data else {}
        profiles = []
        profile_options = []
        known_loads = ()
        # Follow the coordinator's behavior for legacy invalid known loads.
        with suppress(ValueError):
            known_loads = parse_known_loads(merged.get(CONF_KNOWN_LOADS))
        for raw in merged.get(CONF_APPLIANCES, []):
            appliance_id = str(raw[CONF_APPLIANCE_ID])
            profiles.append(
                ConfiguredProfile(
                    appliance_id, raw[CONF_APPLIANCE_NAME], bool(raw.get(CONF_DEDICATED_METER))
                )
            )
            observed = coordinator.patterns.appliance_stats(raw) if coordinator else None
            result = results.get(appliance_id)
            rate = result["confirmation_pct"] if result else None
            evidence[ProfileLink(entry.entry_id, appliance_id)] = ProfileEvidence(
                (float(raw[CONF_MIN_POWER_W]), float(raw[CONF_MAX_POWER_W])),
                rate,
                result["confirmed"] + result["not_confirmed"] if result else None,
                observed.get("events") if observed else None,
            )
            unique = f"{entry.entry_id}_{appliance_id}"
            profile_options.append(
                {
                    "id": appliance_id,
                    "name": raw[CONF_APPLIANCE_NAME],
                    "running_entity": registry.async_get_entity_id(
                        "binary_sensor", DOMAIN, f"{unique}_running"
                    ),
                    "reference_entity": registry.async_get_entity_id(
                        "sensor", DOMAIN, f"{unique}_reference_confirmation"
                    ),
                    "confirmation": rate,
                }
            )
        lines.append(
            ConfiguredLine(
                entry.entry_id,
                name,
                meter,
                tuple(merged.get(CONF_SUBMETER_ENTITIES) or ()),
                tuple(profiles),
                known_loads,
            )
        )
        options.append({"id": entry.entry_id, "name": name, "profiles": profile_options})
    return lines, evidence, {"lines": options}


def _sources(
    hass: HomeAssistant, lines: list[ConfiguredLine], diagram: Diagram
) -> tuple[dict[str, str], dict[str, MeterSource], list[dict[str, str]]]:
    registry = er.async_get(hass)
    power_states = {
        state.entity_id
        for state in hass.states.async_all("sensor")
        if state.attributes.get("device_class") == "power"
        or state.attributes.get("unit_of_measurement") in {"W", "kW", "mW", "MW"}
    }
    power = {
        entity
        for entity in power_states
        if (entry := registry.async_get(entity)) is None or entry.platform != DOMAIN
    }
    known = {load.entity_id for line in lines for load in line.known_loads}
    for line in lines:
        power.update((line.meter, *line.submeters))
    power.update(meter.entity_id for meter in diagram.meters)
    names, sources = _entity_sources(hass, power | known)
    options = [
        {
            "id": entity,
            "name": sources[entity].name,
            "technology": sources[entity].technology,
            "kind": sources[entity].kind,
            "mounting": sources[entity].resolved_mounting,
        }
        for entity in sorted(power, key=lambda entity: (names[entity].casefold(), entity))
    ]
    return names, sources, options


@callback
def register_diagram_commands(hass: HomeAssistant) -> None:
    """Register a shared store and the panel's endpoints."""
    hass.data[_STORE_KEY] = DiagramStore(hass)
    for handler in (
        websocket_get,
        websocket_save,
        websocket_propose,
        websocket_recommend,
        websocket_sync_lines,
    ):
        websocket_api.async_register_command(hass, handler)


async def async_sync_lines_from_diagram(
    hass: HomeAssistant, diagram: Diagram | None = None
) -> dict[str, Any]:
    """Update Hass-NILM lines with sub-meters, known loads and upstream meter from the diagram."""
    if diagram is None:
        diagram, _ = await hass.data[_STORE_KEY].async_get()
    analysis = DiagramAnalysis(diagram)
    updated: list[dict[str, Any]] = []
    for entry in hass.config_entries.async_entries(DOMAIN):
        merged = {**entry.data, **entry.options}
        parent_meter = merged.get(CONF_PARENT_POWER_ENTITY)
        if not parent_meter:
            continue
        dedicated = {
            str(raw[CONF_APPLIANCE_ID])
            for raw in merged.get(CONF_APPLIANCES, [])
            if raw.get(CONF_DEDICATED_METER)
        }
        derived = analysis.derive_line_inputs(
            entry.entry_id, str(parent_meter), dedicated_appliances=dedicated
        )
        if derived is None:
            continue
        # Never empty a line from an incomplete diagram: keep what is configured when the
        # diagram yields no sub-meters or no known loads (e.g. lights without wattage notes).
        new_subs = derived["submeter_entities"] or list(merged.get(CONF_SUBMETER_ENTITIES) or [])
        new_known = derived["known_loads"] or merged.get(CONF_KNOWN_LOADS) or []
        new_up = derived["upstream_power_entity"] or ""
        virtual_meter = derived.get("virtual_meter")
        new_virtual = virtual_meter["name"] if virtual_meter else ""
        new_options = {
            **entry.options,
            CONF_SUBMETER_ENTITIES: new_subs,
            CONF_KNOWN_LOADS: new_known,
            CONF_KNOWN_LOADS_JSON: ""
            if derived["known_loads"]
            else merged.get(CONF_KNOWN_LOADS_JSON, ""),
            CONF_UPSTREAM_POWER_ENTITY: new_up,
            CONF_VIRTUAL_METER_NAME: new_virtual,
        }
        if (new_subs or new_known) and float(merged.get(CONF_SKEW_HOLD_S, 0.0)) <= 0.0:
            new_options[CONF_SKEW_HOLD_S] = DEFAULT_SKEW_HOLD_S
        if new_options != entry.options:
            hass.config_entries.async_update_entry(entry, options=new_options)
        updated.append(
            {
                "config_entry_id": entry.entry_id,
                "line": entry.title,
                "submeter_entities": new_subs,
                "known_loads": new_known,
                "upstream_power_entity": new_up or None,
                "virtual_meter": virtual_meter,
            }
        )
    return {"updated_lines": updated}


@websocket_api.websocket_command({"type": f"{DOMAIN}/diagram/get"})
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_get(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, message: dict[str, Any]
) -> None:
    diagram, revision = await hass.data[_STORE_KEY].async_get()
    lines, _, options = _configuration(hass)
    _, _, options["meters"] = _sources(hass, lines, diagram)
    connection.send_result(
        message["id"],
        {
            "diagram": diagram.as_dict(),
            "revision": revision,
            **options,
        },
    )


@websocket_api.websocket_command(
    {
        "type": f"{DOMAIN}/diagram/save",
        vol.Required("diagram"): dict,
        vol.Optional("revision"): vol.All(int, vol.Range(min=0)),
        vol.Optional("validate_only", default=False): bool,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_save(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, message: dict[str, Any]
) -> None:
    try:
        diagram = Diagram.from_dict(message["diagram"])
        if message["validate_only"]:
            result = {"diagram": diagram.as_dict()}
        else:
            if type(message.get("revision")) is not int:
                raise ValueError("missing_revision")
            revision = await hass.data[_STORE_KEY].async_save(diagram, message["revision"])
            result = {"revision": revision}
    except ValueError as err:
        connection.send_error(message["id"], "invalid_diagram", str(err))
    else:
        connection.send_result(message["id"], result)


@websocket_api.websocket_command(
    {
        "type": f"{DOMAIN}/diagram/sync_lines",
        vol.Optional("diagram"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_sync_lines(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, message: dict[str, Any]
) -> None:
    try:
        diagram = Diagram.from_dict(message["diagram"]) if "diagram" in message else None
        result = await async_sync_lines_from_diagram(hass, diagram)
    except ValueError as err:
        connection.send_error(message["id"], "invalid_diagram", str(err))
    else:
        connection.send_result(message["id"], result)


@websocket_api.websocket_command({"type": f"{DOMAIN}/diagram/propose"})
@websocket_api.require_admin
@callback
def websocket_propose(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, message: dict[str, Any]
) -> None:
    lines, _, _ = _configuration(hass)
    names, sources, _ = _sources(hass, lines, Diagram())
    diagram, warnings = propose_diagram(lines, sources, names)
    connection.send_result(message["id"], {"diagram": diagram.as_dict(), "warnings": warnings})


@websocket_api.websocket_command(
    {
        "type": f"{DOMAIN}/diagram/recommend",
        vol.Optional("node_id"): str,
        vol.Optional("diagram"): dict,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_recommend(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, message: dict[str, Any]
) -> None:
    try:
        if "diagram" in message:
            diagram = Diagram.from_dict(message["diagram"])
        else:
            diagram, _ = await hass.data[_STORE_KEY].async_get()
        _, evidence, _ = _configuration(hass)
        analysis = DiagramAnalysis(diagram, evidence)
        result = (
            {"advice": analysis.recommend(message["node_id"])}
            if "node_id" in message
            else {"suggestions": analysis.suggestions()}
        )
    except ValueError as err:
        connection.send_error(message["id"], "invalid_diagram", str(err))
    else:
        connection.send_result(message["id"], result)
