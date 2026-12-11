"""Resolve learned patterns through Home Assistant Repairs."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult
from homeassistant.helpers import selector

from .const import DOMAIN
from .discovery_manager import PatternResolutionError


class PatternNamingFlow(RepairsFlow):
    """Ask the user to name, merge or ignore a discovered load pattern."""

    def __init__(self, entry_id: str, pattern_id: str) -> None:
        self._entry_id = entry_id
        self._pattern_id = pattern_id

    def _manager(self):
        coord = self.hass.data.get(DOMAIN, {}).get(self._entry_id)
        return getattr(coord, "patterns", None)

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        manager = self._manager()
        if manager is None:
            return self.async_abort(reason="line_not_loaded")
        options = ["name_it", "ignore"]
        if manager.merge_targets(self._pattern_id):
            options.insert(1, "merge")
        return self.async_show_menu(step_id="init", menu_options=options)

    async def async_step_name_it(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            name = str(user_input.get("name", "")).strip()
            manager = self._manager()
            if not name:
                errors["name"] = "name_required"
            elif manager is None:
                return self.async_abort(reason="line_not_loaded")
            else:
                try:
                    await manager.async_resolve(self._pattern_id, name)
                except PatternResolutionError as err:
                    if str(err) == "pattern_changed":
                        return self.async_abort(reason="pattern_changed")
                    errors["name"] = "name_in_use"
                else:
                    return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="name_it",
            data_schema=vol.Schema({vol.Required("name"): str}),
            errors=errors,
        )

    async def async_step_merge(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        manager = self._manager()
        if manager is None:
            return self.async_abort(reason="line_not_loaded")
        targets = manager.merge_targets(self._pattern_id)
        if not targets:
            return self.async_abort(reason="pattern_changed")
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                await manager.async_merge(
                    self._pattern_id, user_input["target"], user_input.get("name", "")
                )
            except PatternResolutionError as err:
                if str(err) == "pattern_changed":
                    errors["target"] = "pattern_changed"
                else:
                    errors["name"] = str(err)
            else:
                return self.async_create_entry(data={})
        return self.async_show_form(
            step_id="merge",
            data_schema=vol.Schema(
                {
                    vol.Required("target"): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(value=value, label=label)
                                for value, label in targets.items()
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional("name"): selector.TextSelector(),
                }
            ),
            errors=errors,
        )

    async def async_step_ignore(self, user_input: dict[str, Any] | None = None) -> FlowResult:
        manager = self._manager()
        if manager is None:
            return self.async_abort(reason="line_not_loaded")
        try:
            await manager.async_resolve(self._pattern_id, None)
        except PatternResolutionError:
            return self.async_abort(reason="pattern_changed")
        return self.async_create_entry(data={})


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Create the fix flow for a pattern issue."""
    data = data or {}
    return PatternNamingFlow(str(data.get("entry_id")), str(data.get("pattern_id")))
