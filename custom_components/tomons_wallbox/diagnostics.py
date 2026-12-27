"""Diagnostics without credentials or key material."""
from __future__ import annotations

import time
from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import TomonsConfigEntry
from .protocol import TAG_WIFI
from .const import CONF_AUTH_ID, CONF_KEYS, CONF_MAC, CONF_MQTT_PASSWORD, CONF_MQTT_USER

TO_REDACT = {CONF_KEYS, CONF_MQTT_USER, CONF_MQTT_PASSWORD, CONF_AUTH_ID, CONF_MAC, "unique_id", "title"}


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: TomonsConfigEntry) -> dict[str, Any]:
    hub = entry.runtime_data
    state = asdict(hub.state)
    state["raw"] = {f"{tag:04x}": value for tag, value in state["raw"].items() if tag != TAG_WIFI}
    for private in ("wifi_ssid", "ip_address"):
        state[private] = "**REDACTED**" if state.get(private) else None
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "key_ids": sorted(int(k) for k in entry.data.get(CONF_KEYS, {})),
        "connected": hub.connected,
        "auth_failed": hub.auth_failed,
        "keys_invalid": hub.keys_invalid,
        "seconds_since_last_frame": None if hub.last_seen is None else round(time.monotonic() - hub.last_seen),
        "supported_tags": {f"{tag:04x}": f"{desc:02x}" for tag, desc in hub.metadata.items()},
        "state": state,
    }
