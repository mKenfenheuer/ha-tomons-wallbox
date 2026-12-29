import ssl

from unittest.mock import patch

from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType

from custom_components.tomons_wallbox.cloud import CloudAccount, CloudDevice, CloudError, InvalidAuth
from custom_components.tomons_wallbox.const import DOMAIN

from .conftest import AUTH_ID, KEYS, MAC

LOGIN = {"email": "me@example.com", "password": "secret"}
FETCH = "custom_components.tomons_wallbox.config_flow.fetch_account"


def account(*devices: CloudDevice) -> CloudAccount:
    devices = devices or (CloudDevice(AUTH_ID, "Tomons EV Charger", MAC, KEYS),)
    return CloudAccount("user_x", "mqtt-pw", "mqtt.example.com", 1883, list(devices))


async def test_user_flow_stores_no_password(hass, fake_client):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    with patch(FETCH, return_value=account()):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    data = result["data"]
    assert data["auth_id"] == AUTH_ID and sorted(data["keys"]) == [str(i) for i in range(16, 24)]
    assert "secret" not in str(data) and "me@example.com" not in str(data)
    assert result["result"].unique_id == "aa:bb:cc:dd:ee:ff"


async def test_errors_then_success(hass, fake_client):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    for effect, error in ((InvalidAuth("x"), "invalid_auth"), (CloudError("x"), "cannot_connect"), (RuntimeError("x"), "unknown")):
        with patch(FETCH, side_effect=effect):
            result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
        assert result["errors"] == {"base": error}
    with patch(FETCH, return_value=CloudAccount("u", "p", "h", 1883, [])):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["errors"] == {"base": "no_devices"}
    with patch(FETCH, return_value=account()):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_device_selection(hass, fake_client):
    second = CloudDevice("f" * 32, "Garage", "11:22:33:44:55:66", KEYS)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    with patch(FETCH, return_value=account(CloudDevice(AUTH_ID, "Carport", MAC, KEYS), second)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["step_id"] == "device"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"auth_id": "f" * 32})
    await hass.async_block_till_done()
    assert result["title"] == "Garage" and result["data"]["auth_id"] == "f" * 32


async def test_already_configured_updates_keys(hass, fake_client, config_entry):
    config_entry.add_to_hass(hass)
    new_keys = {k: (bytes([k + 1]) * 16, iv) for k, (_, iv) in KEYS.items()}
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    with patch(FETCH, return_value=account(CloudDevice("9" * 32, "Tomons EV Charger", MAC, new_keys))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert config_entry.data["auth_id"] == "9" * 32 and config_entry.data["keys"]["16"][0] == (bytes([17]) * 16).hex()


async def test_reauth(hass, fake_client, config_entry):
    config_entry.add_to_hass(hass)
    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    with patch(FETCH, return_value=account(CloudDevice("9" * 32, "Other", "11:22:33:44:55:66", KEYS))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    assert result["errors"] == {"base": "device_missing"}
    with patch(FETCH, return_value=account(CloudDevice("9" * 32, "Tomons EV Charger", MAC, KEYS))):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], LOGIN)
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert config_entry.data["auth_id"] == "9" * 32


async def test_options_validate_broker(hass, fake_client, config_entry):
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"broker": "bad host;rm", "port": 1883})
    assert result["errors"] == {"broker": "invalid_host"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"broker": " 10.0.0.5 ", "port": 1884})
    await hass.async_block_till_done()
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert fake_client.instances[-1].endpoint == ("10.0.0.5", 1884) and fake_client.instances[-1].tls_context is None
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], {"broker": "broker.example.com", "port": 8883, "tls": True})
    await hass.async_block_till_done()
    context = fake_client.instances[-1].tls_context
    assert isinstance(context, ssl.SSLContext) and context.verify_mode is ssl.CERT_REQUIRED and context.check_hostname


async def test_password_is_masked(hass):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    fields = {str(key): value for key, value in result["data_schema"].schema.items()}
    assert fields["password"].config["type"] == "password"
