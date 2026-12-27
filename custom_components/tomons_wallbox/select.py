"""Charge mode."""
from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry, translated_error
from .entity import TomonsEntity
from .hub import WallboxError
from .protocol import CHARGE_MODES


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([TomonsChargeMode(entry)])


class TomonsChargeMode(TomonsEntity, SelectEntity):
    _attr_options = list(CHARGE_MODES)
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "charge_mode")

    @property
    def current_option(self) -> str | None:
        return self.hub.state.charge_mode

    async def async_select_option(self, option: str) -> None:
        try:
            await self.hub.set_charge_mode(option)
        except WallboxError as err:
            raise translated_error(err) from err
