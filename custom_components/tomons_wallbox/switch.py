"""Start and pause charging."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import TomonsConfigEntry, translated_error
from .entity import TomonsEntity
from .hub import WallboxError
from .protocol import STATE_CHARGING, TAG_CONTACTOR_WARNING, TAG_GROUND_WARNING, TAG_PHASE_WARNING

WARNINGS = {"contactor_warning": TAG_CONTACTOR_WARNING, "ground_fault_warning": TAG_GROUND_WARNING,
            "phase_loss_warning": TAG_PHASE_WARNING}



async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([TomonsChargingSwitch(entry), TomonsLockSwitch(entry),
                        *(TomonsWarningSwitch(entry, key, tag) for key, tag in WARNINGS.items())])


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


class TomonsLockSwitch(TomonsEntity, SwitchEntity):
    """Charge lock: on means charging needs a release in the app."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: TomonsConfigEntry) -> None:
        super().__init__(entry, "charge_lock")

    @property
    def is_on(self) -> bool | None:
        return self.hub.state.locked

    async def _send(self, locked: bool) -> None:
        try:
            await self.hub.set_locked(locked)
        except WallboxError as err:
            raise translated_error(err) from err

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send(False)


class TomonsWarningSwitch(TomonsEntity, SwitchEntity):
    """One of the protective warnings the app offers as a setting."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: TomonsConfigEntry, key: str, tag: int) -> None:
        super().__init__(entry, key)
        self._tag = tag

    @property
    def is_on(self) -> bool | None:
        return self.hub.state.warnings.get(self._tag)

    async def _send(self, on: bool) -> None:
        try:
            await self.hub.set_warning(self._tag, on)
        except WallboxError as err:
            raise translated_error(err) from err

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._send(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._send(False)
