"""Config flow: one-time cloud login to fetch the device keys."""
from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import format_mac
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from .cloud import CloudAccount, CloudDevice, CloudError, InvalidAuth, fetch_account, valid_host
from .const import (CONF_AUTH_ID, CONF_BROKER, CONF_KEYS, CONF_MAC, CONF_MQTT_PASSWORD, CONF_MQTT_USER, CONF_NAME,
                    CONF_PORT, CONF_TLS, DEFAULT_BROKER, DEFAULT_PORT, DOMAIN)

_LOGGER = logging.getLogger(__name__)
LOGIN_SCHEMA = vol.Schema({
    vol.Required(CONF_EMAIL): TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")),
    vol.Required(CONF_PASSWORD): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")),
})


def _entry_data(account: CloudAccount, device: CloudDevice) -> dict[str, Any]:
    return {
        CONF_AUTH_ID: device.auth_id,
        CONF_NAME: device.name,
        CONF_MAC: device.mac,
        CONF_KEYS: {str(k): [key.hex(), iv.hex()] for k, (key, iv) in device.keys.items()},
        CONF_MQTT_USER: account.mqtt_user,
        CONF_MQTT_PASSWORD: account.mqtt_password,
        CONF_BROKER: account.broker or DEFAULT_BROKER,
        CONF_PORT: account.port or DEFAULT_PORT,
    }


class TomonsConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._account: CloudAccount | None = None

    async def _login(self, user_input: dict[str, Any], errors: dict[str, str]) -> CloudAccount | None:
        try:
            account = await fetch_account(async_get_clientsession(self.hass), user_input[CONF_EMAIL], user_input[CONF_PASSWORD])
        except InvalidAuth:
            errors["base"] = "invalid_auth"
        except CloudError as err:
            _LOGGER.warning("Tomons cloud request failed: %s", err)
            errors["base"] = "cannot_connect"
        except Exception:
            _LOGGER.exception("Unexpected error during login")
            errors["base"] = "unknown"
        else:
            if account.devices:
                return account
            errors["base"] = "no_devices"
        return None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None and (account := await self._login(user_input, errors)):
            self._account = account
            if len(account.devices) == 1:
                return await self._create(account.devices[0])
            return await self.async_step_device()
        return self.async_show_form(step_id="user", data_schema=LOGIN_SCHEMA, errors=errors)

    async def async_step_device(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        assert self._account
        devices = {d.auth_id: d for d in self._account.devices}
        if user_input is not None:
            return await self._create(devices[user_input[CONF_AUTH_ID]])
        choices = {d.auth_id: f"{d.name} ({d.mac})" for d in devices.values()}
        return self.async_show_form(step_id="device", data_schema=vol.Schema({vol.Required(CONF_AUTH_ID): vol.In(choices)}))

    async def _create(self, device: CloudDevice) -> ConfigFlowResult:
        assert self._account
        # The MAC stays the same when the wallbox is paired again; auth_id and keys change.
        await self.async_set_unique_id(format_mac(device.mac) if device.mac else device.auth_id)
        self._abort_if_unique_id_configured(updates=_entry_data(self._account, device))
        return self.async_create_entry(title=device.name, data=_entry_data(self._account, device))

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Fetch fresh keys and credentials, e.g. after the wallbox was paired again."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None and (account := await self._login(user_input, errors)):
            device = next((d for d in account.devices if entry.unique_id in (format_mac(d.mac) if d.mac else None, d.auth_id)), None)
            if device is None:
                errors["base"] = "device_missing"
            else:
                return self.async_update_reload_and_abort(entry, data=_entry_data(account, device))
        return self.async_show_form(step_id="reauth_confirm", data_schema=LOGIN_SCHEMA, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(entry: ConfigEntry) -> OptionsFlow:
        return TomonsOptionsFlow()


class TomonsOptionsFlow(OptionsFlow):
    """Optional broker override, e.g. a local broker the wallbox is redirected to."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_BROKER] = user_input[CONF_BROKER].strip()
            if not valid_host(user_input[CONF_BROKER]):
                errors[CONF_BROKER] = "invalid_host"
            else:
                return self.async_create_entry(data=user_input)
        entry = self.config_entry
        schema = vol.Schema({
            vol.Required(CONF_BROKER, default=entry.options.get(CONF_BROKER) or entry.data.get(CONF_BROKER) or DEFAULT_BROKER): str,
            vol.Required(CONF_PORT, default=int(entry.options.get(CONF_PORT) or entry.data.get(CONF_PORT) or DEFAULT_PORT)):
                vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
            vol.Required(CONF_TLS, default=bool(entry.options.get(CONF_TLS, False))): bool,
        })
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
