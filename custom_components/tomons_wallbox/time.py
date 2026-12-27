"""Start and end of the scheduled charging window."""
from __future__ import annotations

from datetime import time

from homeassistant.components.time import TimeEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry, translated_error
from .entity import TomonsEntity
from .hub import WallboxError


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([TomonsScheduleTime(entry, "schedule_start", 0), TomonsScheduleTime(entry, "schedule_end", 2)])


class TomonsScheduleTime(TomonsEntity, TimeEntity):
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: TomonsConfigEntry, key: str, offset: int) -> None:
        super().__init__(entry, key)
        self._offset = offset

    @property
    def native_value(self) -> time | None:
        schedule = self.hub.state.schedule
        return None if schedule is None else time(schedule[self._offset], schedule[self._offset + 1])

    async def async_set_value(self, value: time) -> None:
        moment = (value.hour, value.minute)
        try:
            await self.hub.set_schedule(**({"start": moment} if self._offset == 0 else {"end": moment}))
        except WallboxError as err:
            raise translated_error(err) from err
