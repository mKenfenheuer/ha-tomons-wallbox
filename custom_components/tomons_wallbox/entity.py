"""Shared entity base."""
from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo, format_mac
from homeassistant.helpers.entity import Entity

from . import TomonsConfigEntry
from .const import CONF_AUTH_ID, CONF_MAC, DOMAIN, MANUFACTURER


class TomonsEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, entry: TomonsConfigEntry, key: str) -> None:
        self.hub = entry.runtime_data
        uid = entry.unique_id or entry.data[CONF_AUTH_ID]
        mac = entry.data.get(CONF_MAC)
        self._attr_unique_id = f"{uid}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, uid)},
            connections={(CONNECTION_NETWORK_MAC, format_mac(mac))} if mac else set(),
            manufacturer=MANUFACTURER,
            model="EV Charger",
            name=entry.title,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(self.hub.add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        return self.hub.available
