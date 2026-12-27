"""Sensors."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorEntityDescription, SensorStateClass
from homeassistant.const import (EntityCategory, UnitOfElectricCurrent, UnitOfElectricPotential, UnitOfEnergy,
                                 UnitOfPower, UnitOfTemperature, UnitOfTime)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry
from .entity import TomonsEntity
from .protocol import WORK_STATES, State


@dataclass(frozen=True, kw_only=True)
class TomonsSensorDescription(SensorEntityDescription):
    value: Callable[[State], float | int | str | None]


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
    TomonsSensorDescription(key="temperature", device_class=SensorDeviceClass.TEMPERATURE, native_unit_of_measurement=UnitOfTemperature.CELSIUS,
                            state_class=SensorStateClass.MEASUREMENT, entity_category=EntityCategory.DIAGNOSTIC, value=lambda s: s.temperature_c),
)


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities(TomonsSensor(entry, d) for d in SENSORS)


class TomonsSensor(TomonsEntity, SensorEntity):
    entity_description: TomonsSensorDescription

    def __init__(self, entry: TomonsConfigEntry, description: TomonsSensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    @property
    def native_value(self):
        return self.entity_description.value(self.hub.state)
