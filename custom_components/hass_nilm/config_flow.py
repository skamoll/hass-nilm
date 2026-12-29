"""Config flow and Options flow for NILM Appliance Disaggregator."""

from __future__ import annotations

import json
from typing import Any

import voluptuous as vol
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.util import slugify

from .const import (
    CONF_APPLIANCE_ID,
    CONF_APPLIANCE_NAME,
    CONF_APPLIANCES,
    CONF_ARCHETYPE,
    CONF_AUTO_CALIBRATE_SUBMETERS,
    CONF_BASELINE_FLOOR_W,
    CONF_DEDICATED_METER,
    CONF_EDGE_TOLERANCE_W,
    CONF_END_IDLE_HOLD_S,
    CONF_HIGH_BLOCK_MIN_S,
    CONF_HIGH_BLOCK_THRESHOLD_W,
    CONF_IDLE_THRESHOLD_W,
    CONF_KNOWN_LOADS_JSON,
    CONF_LEARN_PATTERNS,
    CONF_LINE_NAME,
    CONF_MAX_DURATION_S,
    CONF_MAX_ON_S,
    CONF_MAX_PAUSE_S,
    CONF_MAX_POWER_W,
    CONF_MEDIAN_WINDOW,
    CONF_MIN_CYCLE_ENERGY_KWH,
    CONF_MIN_HIGH_BLOCKS,
    CONF_MIN_ON_S,
    CONF_MIN_POWER_W,
    CONF_MIN_RUNNING_ENERGY_KWH,
    CONF_NOMINAL_POWER_W,
    CONF_OFF_DEBOUNCE_S,
    CONF_PARENT_POWER_ENTITY,
    CONF_PHASES,
    CONF_PHASES_JSON,
    CONF_PRIORITY,
    CONF_PROGRAMS,
    CONF_PROGRAMS_JSON,
    CONF_SKEW_HOLD_S,
    CONF_SUBMETER_ENTITIES,
    CONF_UPSTREAM_POWER_ENTITY,
    DEFAULT_BASELINE_FLOOR_W,
    DEFAULT_MEDIAN_WINDOW,
    DEFAULT_SKEW_HOLD_S,
    DOMAIN,
)
from .coordinator import dict_to_appliance_profile
from .engine import Archetype
from .engine.known_loads import parse_known_loads

_PROFILE_JSON_FIELDS = (
    (CONF_PHASES, CONF_PHASES_JSON),
    (CONF_PROGRAMS, CONF_PROGRAMS_JSON),
)


def _line_schema(defaults: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(
                CONF_LINE_NAME, default=defaults.get(CONF_LINE_NAME, "Home Mains")
            ): selector.TextSelector(),
            vol.Required(
                CONF_PARENT_POWER_ENTITY,
                default=defaults.get(CONF_PARENT_POWER_ENTITY, vol.UNDEFINED),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain="sensor",
                    device_class=SensorDeviceClass.POWER,
                )
            ),
            vol.Optional(
                CONF_SUBMETER_ENTITIES,
                default=list(defaults.get(CONF_SUBMETER_ENTITIES, [])),
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain="sensor",
                    device_class=SensorDeviceClass.POWER,
                    multiple=True,
                )
            ),
            vol.Optional(
                CONF_SKEW_HOLD_S,
                default=float(defaults.get(CONF_SKEW_HOLD_S, DEFAULT_SKEW_HOLD_S)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=120,
                    step=1,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MEDIAN_WINDOW,
                default=int(defaults.get(CONF_MEDIAN_WINDOW, DEFAULT_MEDIAN_WINDOW)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=15, step=2, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(
                CONF_BASELINE_FLOOR_W,
                default=float(defaults.get(CONF_BASELINE_FLOOR_W, DEFAULT_BASELINE_FLOOR_W)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=5000,
                    step=5,
                    unit_of_measurement="W",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_KNOWN_LOADS_JSON,
                default=str(defaults.get(CONF_KNOWN_LOADS_JSON, "")),
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            # Scale sub-meters to the parent by energy over ~a day (corrects their gain).
            vol.Optional(
                CONF_AUTO_CALIBRATE_SUBMETERS,
                default=bool(defaults.get(CONF_AUTO_CALIBRATE_SUBMETERS, False)),
            ): selector.BooleanSelector(),
            # Off: the line keeps measuring, but no new-appliance questions in Repairs.
            vol.Optional(
                CONF_LEARN_PATTERNS,
                default=bool(defaults.get(CONF_LEARN_PATTERNS, True)),
            ): selector.BooleanSelector(),
            # Faster meter upstream of this line (e.g. the RCD clamp): cycle edges are
            # anchored to it. Leave empty to keep anchoring off.
            vol.Optional(
                CONF_UPSTREAM_POWER_ENTITY,
                description={"suggested_value": defaults.get(CONF_UPSTREAM_POWER_ENTITY) or None},
            ): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class=SensorDeviceClass.POWER)
            ),
        }
    )


def _appliance_schema(defaults: dict[str, Any] | None = None) -> vol.Schema:
    d = defaults or {}
    return vol.Schema(
        {
            vol.Required(
                CONF_APPLIANCE_NAME, default=d.get(CONF_APPLIANCE_NAME, "")
            ): selector.TextSelector(),
            vol.Required(
                CONF_ARCHETYPE, default=d.get(CONF_ARCHETYPE, Archetype.STEP.value)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[a.value for a in Archetype],
                    mode=selector.SelectSelectorMode.DROPDOWN,
                    translation_key="archetype",
                )
            ),
            vol.Required(
                CONF_MIN_POWER_W, default=float(d.get(CONF_MIN_POWER_W, 100.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1,
                    max=25000,
                    step=5,
                    unit_of_measurement="W",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Required(
                CONF_MAX_POWER_W, default=float(d.get(CONF_MAX_POWER_W, 2500.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=5,
                    max=25000,
                    step=10,
                    unit_of_measurement="W",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_NOMINAL_POWER_W, default=float(d.get(CONF_NOMINAL_POWER_W) or 0)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=25000, unit_of_measurement="W", mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(
                CONF_EDGE_TOLERANCE_W, default=float(d.get(CONF_EDGE_TOLERANCE_W, 80.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=5,
                    max=2000,
                    step=5,
                    unit_of_measurement="W",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MIN_ON_S, default=float(d.get(CONF_MIN_ON_S, 15.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=3600,
                    step=5,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MAX_ON_S, default=float(d.get(CONF_MAX_ON_S, 14400.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=60,
                    max=86400,
                    step=60,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MAX_DURATION_S, default=float(d.get(CONF_MAX_DURATION_S, 0.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=86400,
                    step=10,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_OFF_DEBOUNCE_S, default=float(d.get(CONF_OFF_DEBOUNCE_S, 0.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=600,
                    step=5,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_IDLE_THRESHOLD_W, default=float(d.get(CONF_IDLE_THRESHOLD_W, 15.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0,
                    max=1000,
                    step=1,
                    unit_of_measurement="W",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_END_IDLE_HOLD_S, default=float(d.get(CONF_END_IDLE_HOLD_S, 180.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=10,
                    max=7200,
                    step=10,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MAX_PAUSE_S, default=float(d.get(CONF_MAX_PAUSE_S, 900.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=10,
                    max=14400,
                    step=10,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_HIGH_BLOCK_THRESHOLD_W,
                default=float(d.get(CONF_HIGH_BLOCK_THRESHOLD_W, 1000.0)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=50,
                    max=25000,
                    step=25,
                    unit_of_measurement="W",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_HIGH_BLOCK_MIN_S, default=float(d.get(CONF_HIGH_BLOCK_MIN_S, 60.0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=5,
                    max=3600,
                    step=5,
                    unit_of_measurement="s",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MIN_CYCLE_ENERGY_KWH,
                default=float(d.get(CONF_MIN_CYCLE_ENERGY_KWH, 0.02)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.0,
                    max=50.0,
                    step=0.01,
                    unit_of_measurement="kWh",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MIN_RUNNING_ENERGY_KWH,
                default=float(d.get(CONF_MIN_RUNNING_ENERGY_KWH, 0.0)),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0.0,
                    max=50.0,
                    step="any",
                    unit_of_measurement="kWh",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(
                CONF_MIN_HIGH_BLOCKS, default=int(d.get(CONF_MIN_HIGH_BLOCKS, 0))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=0, max=20, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(
                CONF_PRIORITY, default=int(d.get(CONF_PRIORITY, 100))
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=1000, step=1, mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(
                CONF_DEDICATED_METER, default=bool(d.get(CONF_DEDICATED_METER, False))
            ): selector.BooleanSelector(),
            vol.Optional(
                CONF_PHASES_JSON, default=str(d.get(CONF_PHASES_JSON, ""))
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
            vol.Optional(
                CONF_PROGRAMS_JSON, default=str(d.get(CONF_PROGRAMS_JSON, ""))
            ): selector.TextSelector(selector.TextSelectorConfig(multiline=True)),
        }
    )


def _validate_appliance_input(user_input: dict[str, Any]) -> dict[str, str]:
    errors: dict[str, str] = {}
    if not str(user_input.get(CONF_APPLIANCE_NAME, "")).strip():
        errors[CONF_APPLIANCE_NAME] = "name_required"
    if float(user_input[CONF_MAX_POWER_W]) < float(user_input[CONF_MIN_POWER_W]):
        errors[CONF_MAX_POWER_W] = "max_below_min"
    for field in (CONF_PHASES_JSON, CONF_PROGRAMS_JSON):
        raw = str(user_input.get(field, "")).strip()
        if raw:
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, list):
                    errors[field] = "invalid_json"
            except ValueError:
                errors[field] = "invalid_json"
    return errors


def _percentile_band(stats: dict[str, Any], median_key: str, range_key: str) -> str:
    """Render a zero-based P10–P90 band with a median marker."""
    low, high = map(float, stats[range_key])
    median = float(stats[median_key])
    width = 24
    scale = max(high, median, 1)
    start, middle, end = (round(value / scale * width) for value in (low, median, high))
    line = ["─"] * (width + 1)
    line[start : end + 1] = ["━"] * (end - start + 1)
    line[middle] = "◆"
    return f"{''.join(line)}   {low:g} / {median:g} / {high:g}"


class HassNilmConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for NILM Appliance Disaggregator."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure a monitored SourceLine."""
        errors: dict[str, str] = {}
        if user_input is not None:
            parent = str(user_input[CONF_PARENT_POWER_ENTITY])
            subs = [s for s in user_input.get(CONF_SUBMETER_ENTITIES, []) if s != parent]
            user_input[CONF_SUBMETER_ENTITIES] = subs
            uid = f"{parent}_{slugify(user_input[CONF_LINE_NAME])}"
            await self.async_set_unique_id(uid)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(
                title=str(user_input[CONF_LINE_NAME]),
                data=user_input,
                options={CONF_APPLIANCES: []},
            )

        return self.async_show_form(
            step_id="user",
            data_schema=_line_schema({}),
            errors=errors,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HassNilmOptionsFlow:
        """Create the options flow."""
        return HassNilmOptionsFlow()


class HassNilmOptionsFlow(OptionsFlow):
    """Manage SourceLine settings and appliance profiles."""

    _selected_appliance: dict[str, Any] | None = None

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Display options menu."""
        self._selected_appliance = None
        menu_options = ["line_settings", "appliances", "add_appliance"]
        return self.async_show_menu(step_id="init", menu_options=menu_options)

    async def async_step_appliances(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """List the appliance profiles on this line."""
        self._selected_appliance = None
        apps = {
            str(app[CONF_APPLIANCE_ID]): app
            for app in self.config_entry.options.get(CONF_APPLIANCES, [])
        }
        if not apps:
            return await self.async_step_appliances_empty()
        if user_input is not None:
            app = apps.get(user_input[CONF_APPLIANCE_ID])
            if app is None:
                return self.async_abort(reason="appliance_changed")
            self._selected_appliance = dict(app)
            return await self.async_step_appliance_details()
        return self.async_show_form(
            step_id="appliances",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_APPLIANCE_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=appliance_id,
                                    label=f"{app[CONF_APPLIANCE_NAME]} · "
                                    f"{float(app[CONF_MIN_POWER_W]):g}–"
                                    f"{float(app[CONF_MAX_POWER_W]):g} W",
                                )
                                for appliance_id, app in sorted(
                                    apps.items(),
                                    key=lambda item: (
                                        str(item[1][CONF_APPLIANCE_NAME]).casefold(),
                                        item[0],
                                    ),
                                )
                            ]
                        )
                    )
                }
            ),
        )

    async def async_step_appliances_empty(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return self.async_show_menu(
            step_id="appliances_empty", menu_options=["add_appliance", "init"]
        )

    async def async_step_appliance_details(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the selected profile, line topology and learned fingerprint."""
        app = self._selected_appliance
        if app is None:
            return self.async_abort(reason="appliance_changed")
        merged = {**self.config_entry.data, **self.config_entry.options}
        coordinator = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        stats = (
            coordinator.patterns.appliance_stats(app)
            if (coordinator is not None and coordinator.patterns is not None)
            else None
        )
        graph: dict[str, str] = {}
        if (
            stats
            and {"power_w", "power_range_w", "duration_min", "duration_range_min"} <= stats.keys()
        ):
            graph = {
                "power": _percentile_band(stats, "power_w", "power_range_w"),
                "duration": _percentile_band(stats, "duration_min", "duration_range_min"),
                "events": str(stats.get("events", "—")),
            }
        return self.async_show_menu(
            step_id="appliance_observed" if graph else "appliance_details",
            menu_options=["edit_appliance", "delete_appliance", "appliances"],
            description_placeholders={
                "name": str(app[CONF_APPLIANCE_NAME]),
                "line": str(merged.get(CONF_LINE_NAME, self.config_entry.title)),
                "parent": str(merged[CONF_PARENT_POWER_ENTITY]),
                "children": ", ".join(merged.get(CONF_SUBMETER_ENTITIES, [])) or "—",
                "archetype": str(app.get(CONF_ARCHETYPE, Archetype.STEP.value)),
                "min": str(app[CONF_MIN_POWER_W]),
                "max": str(app[CONF_MAX_POWER_W]),
                **graph,
            },
        )

    async def async_step_appliance_observed(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        return await self.async_step_appliance_details()

    async def async_step_edit_appliance(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Edit an existing profile without replacing its identity."""
        app = self._selected_appliance
        if app is None or app not in self.config_entry.options.get(CONF_APPLIANCES, []):
            return self.async_abort(reason="appliance_changed")
        defaults = dict(app)
        for field, json_field in _PROFILE_JSON_FIELDS:
            if app.get(field):
                defaults[json_field] = json.dumps(app[field], ensure_ascii=False, indent=2)
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_appliance_input(user_input)
            if not errors:
                edited = {**app, **user_input, CONF_APPLIANCE_ID: app[CONF_APPLIANCE_ID]}
                for field, json_field in _PROFILE_JSON_FIELDS:
                    if json_field in user_input and user_input[json_field] != defaults.get(
                        json_field, ""
                    ):
                        edited.pop(field, None)
                try:
                    dict_to_appliance_profile(edited)
                except (KeyError, TypeError, ValueError):
                    errors["base"] = "invalid_fingerprint"
                else:
                    return self._save_appliances(
                        [
                            edited if item == app else item
                            for item in self.config_entry.options.get(CONF_APPLIANCES, [])
                        ]
                    )
            defaults.update(user_input)
        return self.async_show_form(
            step_id="edit_appliance",
            data_schema=_appliance_schema(defaults),
            errors=errors,
        )

    async def async_step_delete_appliance(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Remove a selected detector after confirmation."""
        app = self._selected_appliance
        apps = self.config_entry.options.get(CONF_APPLIANCES, [])
        if app is None or app not in apps:
            return self.async_abort(reason="appliance_changed")
        if user_input is not None and user_input.get("confirm"):
            return self._save_appliances([item for item in apps if item != app])
        return self.async_show_form(
            step_id="delete_appliance",
            description_placeholders={"name": str(app[CONF_APPLIANCE_NAME])},
            data_schema=vol.Schema(
                {
                    vol.Required("confirm", default=False): selector.BooleanSelector(),
                }
            ),
        )

    def _save_appliances(self, apps: list[dict[str, Any]]) -> ConfigFlowResult:
        return self.async_create_entry(
            title="",
            data={**self.config_entry.options, CONF_APPLIANCES: apps},
        )

    async def async_step_line_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Update SourceLine parameters."""
        merged = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            parent = str(user_input[CONF_PARENT_POWER_ENTITY])
            user_input[CONF_SUBMETER_ENTITIES] = [
                s for s in user_input.get(CONF_SUBMETER_ENTITIES, []) if s != parent
            ]
            try:
                parse_known_loads(user_input.get(CONF_KNOWN_LOADS_JSON))
            except ValueError:
                return self.async_show_form(
                    step_id="line_settings",
                    data_schema=_line_schema({**merged, **user_input}),
                    errors={CONF_KNOWN_LOADS_JSON: "invalid_known_loads"},
                )
            # An emptied optional selector is absent from user_input: clear it explicitly.
            user_input.setdefault(CONF_UPSTREAM_POWER_ENTITY, "")
            new_opts = {
                **self.config_entry.options,
                **user_input,
                CONF_APPLIANCES: list(self.config_entry.options.get(CONF_APPLIANCES, [])),
            }
            return self.async_create_entry(title="", data=new_opts)

        return self.async_show_form(
            step_id="line_settings",
            data_schema=_line_schema(merged),
        )

    async def async_step_add_appliance(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add or update an appliance detector profile."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _validate_appliance_input(user_input)
            if not errors:
                apps = list(self.config_entry.options.get(CONF_APPLIANCES, []))
                aid = slugify(str(user_input[CONF_APPLIANCE_NAME]))
                record = {**user_input, CONF_APPLIANCE_ID: aid}
                apps = [a for a in apps if a.get(CONF_APPLIANCE_ID) != aid]
                apps.append(record)
                return self.async_create_entry(
                    title="",
                    data={**self.config_entry.options, CONF_APPLIANCES: apps},
                )

        return self.async_show_form(
            step_id="add_appliance",
            data_schema=_appliance_schema(user_input),
            errors=errors,
        )

    async def async_step_remove_appliance(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Remove an existing appliance profile."""
        apps = list(self.config_entry.options.get(CONF_APPLIANCES, []))
        if user_input is not None:
            target = str(user_input[CONF_APPLIANCE_ID])
            remaining = [a for a in apps if a.get(CONF_APPLIANCE_ID) != target]
            return self.async_create_entry(
                title="",
                data={**self.config_entry.options, CONF_APPLIANCES: remaining},
            )

        select_opts = [
            selector.SelectOptionDict(
                value=str(a[CONF_APPLIANCE_ID]),
                label=f"{a[CONF_APPLIANCE_NAME]} ({a.get(CONF_ARCHETYPE, 'step')})",
            )
            for a in apps
        ]
        return self.async_show_form(
            step_id="remove_appliance",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_APPLIANCE_ID): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=select_opts,
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    )
                }
            ),
        )
