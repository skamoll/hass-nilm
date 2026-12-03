"""Sensor platform for NILM Appliance Disaggregator."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    RestoreSensor,
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfEnergy, UnitOfPower
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import NilmLineCoordinator
from .engine import ApplianceStatus, LineFrame
from .engine.self_check import CheckCounts
from .entity import NilmApplianceEntity, NilmLineEntity, appliance_device_info, line_device_info
from .self_check import ReferenceSelfCheck


@dataclass(frozen=True, kw_only=True)
class LineSensorDescription(SensorEntityDescription):
    """Describe a SourceLine diagnostic sensor."""

    value_fn: Callable[[LineFrame], Any]


LINE_SENSORS: tuple[LineSensorDescription, ...] = (
    LineSensorDescription(
        key="residual_power",
        translation_key="residual_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.filtered_residual_w,
    ),
    LineSensorDescription(
        key="submeters_power",
        translation_key="submeters_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.submeters_power_w,
    ),
    LineSensorDescription(
        key="inferred_power",
        translation_key="inferred_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.total_inferred_power_w,
    ),
    LineSensorDescription(
        key="unexplained_power",
        translation_key="unexplained_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.unexplained_power_w,
    ),
    LineSensorDescription(
        key="imbalance_power",
        translation_key="imbalance_power",
        device_class=SensorDeviceClass.POWER,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfPower.WATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.imbalance_w,
    ),
    LineSensorDescription(
        key="energy_parent_today",
        translation_key="energy_parent_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.energy_parent_today_kwh,
    ),
    LineSensorDescription(
        key="energy_submeters_today",
        translation_key="energy_submeters_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.energy_submeters_today_kwh,
    ),
    LineSensorDescription(
        key="energy_imbalance_today",
        translation_key="energy_imbalance_today",
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        suggested_display_precision=3,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.energy_imbalance_today_kwh,
    ),
    LineSensorDescription(
        key="energy_closure",
        translation_key="energy_closure",
        native_unit_of_measurement="%",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda f: f.energy_closure_pct,
    ),
)


class NilmLineDiagnosticSensor(NilmLineEntity, SensorEntity):
    """Diagnostic power sensor on the SourceLine device."""

    entity_description: LineSensorDescription

    def __init__(
        self, coordinator: NilmLineCoordinator, description: LineSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        frame = self.coordinator.data
        return None if frame is None else self.entity_description.value_fn(frame)


class NilmAppliancePowerSensor(NilmApplianceEntity, SensorEntity):
    """Conservation-bounded instantaneous power sensor for an appliance."""

    _attr_translation_key = "appliance_power"
    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT

    def __init__(
        self,
        coordinator: NilmLineCoordinator,
        appliance_id: str,
        appliance_name: str,
        archetype_label: str,
    ) -> None:
        super().__init__(coordinator, appliance_id, appliance_name, archetype_label, "power")

    @property
    def native_value(self) -> float | None:
        frame = self.coordinator.data
        if frame is None or self._appliance_id not in frame.appliances:
            return None
        return frame.appliances[self._appliance_id].attributed_power_w


class NilmApplianceEnergySensor(NilmApplianceEntity, RestoreSensor):
    """Cumulative kWh sensor (trapezoidal Riemann + RestoreSensor) ready for Energy Dashboard."""

    _attr_translation_key = "appliance_energy"
    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR

    def __init__(
        self,
        coordinator: NilmLineCoordinator,
        appliance_id: str,
        appliance_name: str,
        archetype_label: str,
    ) -> None:
        super().__init__(coordinator, appliance_id, appliance_name, archetype_label, "energy")
        self._restored_kwh: float = 0.0

    async def async_added_to_hass(self) -> None:
        """Restore cumulative kWh across Home Assistant restarts."""
        await super().async_added_to_hass()
        last_data = await self.async_get_last_sensor_data()
        if last_data is not None and last_data.native_value is not None:
            try:
                val = float(last_data.native_value)
            except (TypeError, ValueError):
                val = 0.0
            if val > 0.0:
                self._restored_kwh = val
                self.coordinator.engine.restore_appliance_energy(self._appliance_id, val)

    @property
    def native_value(self) -> float:
        frame = self.coordinator.data
        if frame is None or self._appliance_id not in frame.appliances:
            return round(self._restored_kwh, 4)
        return frame.appliances[self._appliance_id].total_energy_kwh


class NilmAppliancePhaseSensor(NilmApplianceEntity, SensorEntity):
    """Current operational phase sensor for an appliance."""

    _attr_translation_key = "appliance_phase"

    def __init__(
        self,
        coordinator: NilmLineCoordinator,
        appliance_id: str,
        appliance_name: str,
        archetype_label: str,
    ) -> None:
        super().__init__(coordinator, appliance_id, appliance_name, archetype_label, "phase")

    def _status(self) -> ApplianceStatus | None:
        frame = self.coordinator.data
        if frame is None:
            return None
        return frame.appliances.get(self._appliance_id)

    @property
    def native_value(self) -> str:
        st = self._status()
        return "off" if st is None else st.phase

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        st = self._status()
        if st is None:
            return {}
        return {
            "archetype": st.archetype.value,
            "current_cycle_energy_kwh": st.current_cycle_energy_kwh,
            "current_cycle_duration_min": st.current_cycle_duration_min,
            "high_blocks_in_cycle": st.high_blocks_in_cycle,
        }


class NilmApplianceLastCycleSensor(NilmApplianceEntity, SensorEntity):
    """Summary sensor for the most recently completed appliance cycle."""

    _attr_translation_key = "appliance_last_cycle"

    def __init__(
        self,
        coordinator: NilmLineCoordinator,
        appliance_id: str,
        appliance_name: str,
        archetype_label: str,
    ) -> None:
        super().__init__(coordinator, appliance_id, appliance_name, archetype_label, "last_cycle")

    @property
    def native_value(self) -> str:
        frame = self.coordinator.data
        st = None if frame is None else frame.appliances.get(self._appliance_id)
        if st is None or st.last_cycle is None:
            return "none"
        return st.last_cycle.matched_program

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        frame = self.coordinator.data
        st = None if frame is None else frame.appliances.get(self._appliance_id)
        if st is None or st.last_cycle is None:
            return {}
        cyc = st.last_cycle
        return {
            "start_time": cyc.start_time.isoformat(),
            "end_time": cyc.end_time.isoformat(),
            "duration_min": cyc.duration_min,
            "energy_kwh": cyc.energy_kwh,
            "peak_power_w": cyc.peak_power_w,
            "high_blocks": cyc.high_blocks,
            "phases_seen": list(cyc.phases_seen),
            "confidence": cyc.confidence,
        }


class NilmReferenceConfirmationSensor(CoordinatorEntity[ReferenceSelfCheck], SensorEntity):
    """Daily reference confirmation for one appliance or the whole line."""

    _attr_has_entity_name = True
    _attr_translation_key = "reference_confirmation"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_suggested_display_precision = 1

    def __init__(
        self, check: ReferenceSelfCheck, device: DeviceInfo, appliance_id: str | None = None
    ) -> None:
        super().__init__(check)
        self._appliance_id = appliance_id
        self._attr_unique_id = (
            f"{check.entry.entry_id}_{appliance_id}_reference_confirmation"
            if appliance_id is not None
            else f"{check.entry.entry_id}_line_reference_confirmation_total"
        )
        self._attr_device_info = device

    @property
    def available(self) -> bool:
        return self.coordinator.reference_entity is not None and super().available

    @property
    def _counts(self) -> CheckCounts | None:
        result = self.coordinator.data
        if result is None:
            return None
        if self._appliance_id is None:
            return result["totals"]
        return result["appliances"].get(self._appliance_id)

    @property
    def native_value(self) -> float | None:
        counts = self._counts
        return counts["confirmation_pct"] if counts else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        result = self.coordinator.data
        counts = self._counts
        if result is None or counts is None:
            return {}
        return {
            "start": result["start"],
            "end": result["end"],
            "reference_entity": result["reference_entity"],
            **{key: value for key, value in counts.items() if key != "confirmation_pct"},
        }


class NilmVirtualMeterSensor(NilmLineEntity, SensorEntity):
    """Virtual power meter for the sole unmetered circuit under a parent meter."""

    _attr_device_class = SensorDeviceClass.POWER
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_suggested_display_precision = 1

    def __init__(self, coordinator: NilmLineCoordinator, meter_name: str) -> None:
        super().__init__(coordinator, "virtual_meter")
        self._attr_name = meter_name

    @property
    def native_value(self) -> float | None:
        frame = self.coordinator.data
        return None if frame is None else frame.unexplained_power_w

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        frame = self.coordinator.data
        if frame is None:
            return {"virtual_meter": True}
        return {
            "virtual_meter": True,
            "submeter_scale": frame.submeter_scale,
            "parent_power_w": frame.parent_power_w,
            "submeters_power_w": frame.submeters_power_w,
        }


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up SourceLine diagnostic sensors and per-appliance NILM sensors."""
    coord: NilmLineCoordinator = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [NilmLineDiagnosticSensor(coord, desc) for desc in LINE_SENSORS]
    if coord.virtual_meter_name:
        entities.append(NilmVirtualMeterSensor(coord, coord.virtual_meter_name))
    for aid, prof in coord.engine.profiles.items():
        arch = prof.archetype.value
        entities.extend(
            [
                NilmAppliancePowerSensor(coord, aid, prof.name, arch),
                NilmApplianceEnergySensor(coord, aid, prof.name, arch),
                NilmAppliancePhaseSensor(coord, aid, prof.name, arch),
                NilmApplianceLastCycleSensor(coord, aid, prof.name, arch),
            ]
        )
    async_add_entities(entities)

    check = coord.self_check
    added = False

    @callback
    def add_reference_sensors() -> None:
        nonlocal added
        if added or check.reference_entity is None:
            return
        added = True
        async_add_entities(
            [
                NilmReferenceConfirmationSensor(check, line_device_info(coord)),
                *(
                    NilmReferenceConfirmationSensor(
                        check,
                        appliance_device_info(coord, aid, profile.name, profile.archetype.value),
                        aid,
                    )
                    for aid, profile in coord.engine.profiles.items()
                ),
            ]
        )

    add_reference_sensors()
    if not added:
        entry.async_on_unload(check.async_add_listener(add_reference_sensors))
