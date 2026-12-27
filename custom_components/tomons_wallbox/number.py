"""Current limit and charge settings."""
from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfElectricCurrent, UnitOfEnergy, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry, translated_error
from .const import MAX_CURRENT_A, MAX_DELAY_MINUTES, MAX_ENERGY_LIMIT_KWH, MIN_CURRENT_A
from .entity import TomonsEntity
from .hub import WallboxError


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([TomonsCurrentLimit(entry), TomonsEnergyLimit(entry), TomonsDelay(entry)])


class TomonsCurrentLimit(TomonsEntity, NumberEntity):
    _attr_device_class = NumberDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "current_limit")

    @property
    def native_min_value(self) -> float:
        return max(MIN_CURRENT_A, self.hub.state.min_current_a or MIN_CURRENT_A)

    @property
    def native_max_value(self) -> float:
        return min(MAX_CURRENT_A, self.hub.state.max_current_a or 16)

    @property
    def native_value(self) -> float | None:
        return self.hub.state.current_limit_a

    async def async_set_native_value(self, value: float) -> None:
        try:
            await self.hub.set_current_limit(value)
        except WallboxError as err:
            raise translated_error(err) from err


class TomonsEnergyLimit(TomonsEntity, NumberEntity):
    """Energy per session in the charge mode "energy limit"."""

    _attr_device_class = NumberDeviceClass.ENERGY
    _attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
    _attr_native_min_value = 1
    _attr_native_max_value = MAX_ENERGY_LIMIT_KWH
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "energy_limit")

    @property
    def native_value(self) -> float | None:
        return self.hub.state.energy_limit_kwh

    async def async_set_native_value(self, value: float) -> None:
        try:
            await self.hub.set_energy_limit(value)
        except WallboxError as err:
            raise translated_error(err) from err


class TomonsDelay(TomonsEntity, NumberEntity):
    """Start delay in the charge mode "delayed"."""

    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.MINUTES
    _attr_native_min_value = 1
    _attr_native_max_value = MAX_DELAY_MINUTES
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "charge_delay")

    @property
    def native_value(self) -> float | None:
        return self.hub.state.delay_minutes

    async def async_set_native_value(self, value: float) -> None:
        try:
            await self.hub.set_delay(value)
        except WallboxError as err:
            raise translated_error(err) from err
