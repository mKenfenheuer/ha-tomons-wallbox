"""Binary sensors."""
from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry
from .entity import TomonsEntity


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([TomonsPlugged(entry), TomonsProblem(entry)])


class TomonsPlugged(TomonsEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PLUG

    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "plugged")

    @property
    def is_on(self) -> bool | None:
        state = self.hub.state.work_state
        return None if state is None else state != 0


class TomonsProblem(TomonsEntity, BinarySensorEntity):
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "problem")

    @property
    def is_on(self) -> bool | None:
        count = self.hub.state.alarm_count
        return None if count is None else count > 0
