"""Tomons Wallbox integration."""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import ssl as ssl_util

from .const import (CONF_AUTH_ID, CONF_BROKER, CONF_KEYS, CONF_MQTT_PASSWORD, CONF_MQTT_USER, CONF_PORT, CONF_TLS,
                    DEFAULT_BROKER, DEFAULT_PORT, DOMAIN, POLL_SECONDS, SLOW_POLL_SECONDS)
from .hub import Hub, WallboxError
from .protocol import ProtocolError

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SENSOR, Platform.SWITCH, Platform.TIME]

type TomonsConfigEntry = ConfigEntry[Hub]


def translated_error(err: WallboxError) -> HomeAssistantError:
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=err.key, translation_placeholders=err.placeholders)


async def async_setup_entry(hass: HomeAssistant, entry: TomonsConfigEntry) -> bool:
    data = entry.data
    try:
        keys = {int(k): (bytes.fromhex(v[0]), bytes.fromhex(v[1])) for k, v in data[CONF_KEYS].items()}
        hub = Hub(
            hass.loop,
            entry.options.get(CONF_BROKER) or data.get(CONF_BROKER) or DEFAULT_BROKER,
            int(entry.options.get(CONF_PORT) or data.get(CONF_PORT) or DEFAULT_PORT),
            data[CONF_MQTT_USER], data[CONF_MQTT_PASSWORD], data[CONF_AUTH_ID], keys,
            ssl_util.client_context() if entry.options.get(CONF_TLS) else None,
        )
    except (KeyError, TypeError, ValueError, ProtocolError) as err:
        # Stored data is unusable; a fresh login repairs it.
        raise ConfigEntryAuthFailed("stored wallbox data is invalid") from err
    entry.runtime_data = hub
    hub.start()

    async def _poll(_now=None) -> None:
        if hub.auth_failed or hub.keys_invalid:
            entry.async_start_reauth(hass)
            return
        if not hub.connected:
            return
        try:
            await hub.poll()
        except WallboxError as err:
            _LOGGER.debug("Poll failed: %s", err.key)

    async def _poll_slow(_now=None) -> None:
        if not hub.connected or hub.auth_failed or hub.keys_invalid:
            return
        try:
            await hub.poll_slow()
        except WallboxError as err:
            _LOGGER.debug("Slow poll failed: %s", err.key)

    async def _first_poll() -> None:
        await _poll()
        await _poll_slow()

    versions: tuple = ()

    def _update_device() -> None:
        """Copy firmware, hardware and product code to the device registry."""
        nonlocal versions
        state = hub.state
        current = (state.firmware_version, state.hardware_version, state.product, state.variant)
        if current == versions or not any(current):
            return
        registry = dr.async_get(hass)
        devices = dr.async_entries_for_config_entry(registry, entry.entry_id)
        if not devices:
            return
        device = devices[0]
        versions = current
        model = "-".join(x for x in (state.product, state.variant) if x)
        registry.async_update_device(device.id, sw_version=state.firmware_version, hw_version=state.hardware_version,
                                     **({"model_id": model} if model else {}))

    polled_since_connect = False

    def _on_change() -> None:
        # Poll as soon as the broker connection is up, and write entity availability.
        nonlocal polled_since_connect
        if not hub.connected:
            polled_since_connect = False
        elif not polled_since_connect:
            polled_since_connect = True
            entry.async_create_background_task(hass, _first_poll(), "tomons_wallbox_first_poll")
        if hub.auth_failed or hub.keys_invalid:
            entry.async_start_reauth(hass)
        _update_device()

    entry.async_on_unload(hub.add_listener(_on_change))
    entry.async_on_unload(async_track_time_interval(hass, _poll_slow, timedelta(seconds=SLOW_POLL_SECONDS)))
    entry.async_on_unload(async_track_time_interval(hass, _poll, timedelta(seconds=POLL_SECONDS)))
    entry.async_on_unload(entry.add_update_listener(_reload))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _reload(hass: HomeAssistant, entry: TomonsConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: TomonsConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await hass.async_add_executor_job(entry.runtime_data.stop)
    return unloaded
