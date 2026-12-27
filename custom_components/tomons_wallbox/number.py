"""Charging current limit."""
from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry, translated_error
from .const import MAX_CURRENT_A, MIN_CURRENT_A
from .entity import TomonsEntity
from .hub import WallboxError


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([TomonsCurrentLimit(entry)])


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
