"""Sensors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import (EntityCategory, UnitOfElectricCurrent, UnitOfElectricPotential, UnitOfEnergy,
                                 UnitOfPower, UnitOfTemperature, UnitOfTime)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from homeassistant.util import dt as dt_util

from . import TomonsConfigEntry
from .entity import TomonsEntity
from .hub import POLL_TAGS, SKIP_TAGS
from .protocol import TYPE_NAMES, WORK_STATES, State, is_readable
from . import protocol as p


@dataclass(frozen=True, kw_only=True)
class TomonsSensorDescription(SensorEntityDescription):
    value: Callable[[State], float | int | str | None]


def _today(state: State) -> float | None:
    days = state.energy_days_wh
    return None if days is None else days[dt_util.now().day - 1] / 1000


def _this_month(state: State) -> float | None:
    months = state.energy_months_wh
    return None if months is None else months[dt_util.now().month - 1] / 1000


# Tags that already feed a named entity or the device registry; no raw sensor for them.
NAMED_TAGS = frozenset(POLL_TAGS) | {
    p.TAG_ENERGY_HOURS, p.TAG_ENERGY_DAYS, p.TAG_ENERGY_MONTHS, p.TAG_ALARMS, p.TAG_LOCK, p.TAG_WIFI,
    p.TAG_PRODUCT, p.TAG_VARIANT, p.TAG_HARDWARE, p.TAG_FIRMWARE, p.TAG_CHARGE, p.TAG_CHARGE_MODE, p.TAG_SCHEDULE,
    p.TAG_ENERGY_LIMIT, p.TAG_DELAY, p.TAG_OVERVOLTAGE, p.TAG_UNDERVOLTAGE, p.TAG_OVERCURRENT, *p.WARNING_TAGS,
}

SENSORS = (
    TomonsSensorDescription(key="status", device_class=SensorDeviceClass.ENUM, options=list(WORK_STATES), value=lambda s: s.status),
    TomonsSensorDescription(key="power", device_class=SensorDeviceClass.POWER, native_unit_of_measurement=UnitOfPower.WATT,
                            state_class=SensorStateClass.MEASUREMENT, value=lambda s: s.power_w),
    TomonsSensorDescription(key="current", device_class=SensorDeviceClass.CURRENT, native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
                            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=1, value=lambda s: s.current_a),
    TomonsSensorDescription(key="voltage", device_class=SensorDeviceClass.VOLTAGE, native_unit_of_measurement=UnitOfElectricPotential.VOLT,
                            state_class=SensorStateClass.MEASUREMENT, suggested_display_precision=0, value=lambda s: s.voltage_v),
    TomonsSensorDescription(key="session_energy", device_class=SensorDeviceClass.ENERGY, native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                            state_class=SensorStateClass.TOTAL_INCREASING, suggested_display_precision=2, value=lambda s: s.session_energy_kwh),
    TomonsSensorDescription(key="session_duration", device_class=SensorDeviceClass.DURATION, native_unit_of_measurement=UnitOfTime.SECONDS,
                            suggested_unit_of_measurement=UnitOfTime.MINUTES, suggested_display_precision=0, value=lambda s: s.session_seconds),
    TomonsSensorDescription(key="total_energy", device_class=SensorDeviceClass.ENERGY, native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                            state_class=SensorStateClass.TOTAL_INCREASING, suggested_display_precision=2, value=lambda s: s.total_energy_kwh),
    TomonsSensorDescription(key="energy_today", device_class=SensorDeviceClass.ENERGY, native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                            state_class=SensorStateClass.TOTAL_INCREASING, suggested_display_precision=2, value=_today),
    TomonsSensorDescription(key="energy_month", device_class=SensorDeviceClass.ENERGY, native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
                            state_class=SensorStateClass.TOTAL_INCREASING, suggested_display_precision=2, value=_this_month),
    TomonsSensorDescription(key="wifi_ssid", entity_category=EntityCategory.DIAGNOSTIC, value=lambda s: s.wifi_ssid),
    TomonsSensorDescription(key="ip_address", entity_category=EntityCategory.DIAGNOSTIC, value=lambda s: s.ip_address),
    TomonsSensorDescription(key="overvoltage_threshold", device_class=SensorDeviceClass.VOLTAGE, native_unit_of_measurement=UnitOfElectricPotential.VOLT,
                            entity_category=EntityCategory.DIAGNOSTIC, suggested_display_precision=0, value=lambda s: s.overvoltage_v),
    TomonsSensorDescription(key="undervoltage_threshold", device_class=SensorDeviceClass.VOLTAGE, native_unit_of_measurement=UnitOfElectricPotential.VOLT,
                            entity_category=EntityCategory.DIAGNOSTIC, suggested_display_precision=0, value=lambda s: s.undervoltage_v),
    TomonsSensorDescription(key="overcurrent_threshold", device_class=SensorDeviceClass.CURRENT, native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
                            entity_category=EntityCategory.DIAGNOSTIC, suggested_display_precision=0, value=lambda s: s.overcurrent_a),
    TomonsSensorDescription(key="temperature", device_class=SensorDeviceClass.TEMPERATURE, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            state_class=SensorStateClass.MEASUREMENT, entity_category=EntityCategory.DIAGNOSTIC, value=lambda s: s.temperature_c),
)


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    hub = entry.runtime_data
    async_add_entities(TomonsSensor(entry, d) for d in SENSORS)
    added: set[int] = set()

    @callback
    def _add_raw() -> None:
        """One disabled diagnostic sensor per readable tag without a known meaning."""
        new = [tag for tag, descriptor in hub.metadata.items()
               if is_readable(descriptor) and tag not in NAMED_TAGS and tag not in SKIP_TAGS and tag not in added]
        if new:
            added.update(new)
            async_add_entities(TomonsRawSensor(entry, tag, hub.metadata[tag]) for tag in new)

    _add_raw()
    entry.async_on_unload(hub.add_listener(_add_raw))


class TomonsSensor(TomonsEntity, SensorEntity):
    entity_description: TomonsSensorDescription

    def __init__(self, entry: TomonsConfigEntry, description: TomonsSensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value(self.hub.state)


class TomonsRawSensor(TomonsEntity, SensorEntity):
    """Undecoded value of one tag, as hexadecimal text."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry: TomonsConfigEntry, tag: int, descriptor: int) -> None:
        code = f"{tag:04X}" if tag > 0xFF else f"{tag:02X}"
        super().__init__(entry, f"raw_{code.lower()}")
        self._tag = tag
        self._attr_translation_key = "raw"
        self._attr_translation_placeholders = {"tag": code}
        self._attr_extra_state_attributes = {"type": TYPE_NAMES.get(descriptor & 15, "unknown"), "writable": (descriptor >> 4) & 3 == 2}

    @property
    def native_value(self) -> str | None:
        value = self.hub.state.raw.get(self._tag)
        return None if value is None else value[:255]
