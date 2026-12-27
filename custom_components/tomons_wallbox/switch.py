"""Start and pause charging."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry, translated_error
from .entity import TomonsEntity
from .hub import WallboxError
from .protocol import STATE_CHARGING



async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([TomonsChargingSwitch(entry)])


class TomonsChargingSwitch(TomonsEntity, SwitchEntity):
    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "charging")

    @property
    def is_on(self) -> bool | None:
        state = self.hub.state.work_state
        return None if state is None else state == STATE_CHARGING

    async def _send(self, on: bool) -> None:
        try:
            await self.hub.set_charging(on)
        except WallboxError as err:
            raise translated_error(err) from err

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send(False)
