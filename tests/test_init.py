import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tomons_wallbox import protocol as p
from custom_components.tomons_wallbox.const import DOMAIN
from custom_components.tomons_wallbox.diagnostics import async_get_config_entry_diagnostics

from .conftest import KEYS, box_frame, entry_data, tag_bytes

PREFIX = "tomons_ev_charger"


async def setup(hass, entry):
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


async def test_entities(hass, fake_client, config_entry):
    await setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED
    expected = {
        f"sensor.{PREFIX}_status": "charging", f"sensor.{PREFIX}_charging_power": "3325",
        f"sensor.{PREFIX}_charging_current": "5.01", f"sensor.{PREFIX}_voltage": "384.3",
        f"sensor.{PREFIX}_session_energy": "0.354", f"sensor.{PREFIX}_temperature": "16",
        f"number.{PREFIX}_current_limit": "6.0", f"switch.{PREFIX}_charging": "on",
        f"binary_sensor.{PREFIX}_vehicle": "on",
    }
    for entity_id, value in expected.items():
        assert hass.states.get(entity_id) is not None, entity_id
        assert hass.states.get(entity_id).state == value, entity_id
    number = hass.states.get(f"number.{PREFIX}_current_limit")
    assert (number.attributes["min"], number.attributes["max"]) == (6, 16)


async def test_control_services(hass, fake_client, config_entry):
    await setup(hass, config_entry)
    client = fake_client.instances[-1]
    await hass.services.async_call("number", "set_value", {"entity_id": f"number.{PREFIX}_current_limit", "value": 11}, blocking=True)
    assert client.writes[-1][:2] == (p.TAG_CURRENT_LIMIT, (1100).to_bytes(2, "big"))
    assert hass.states.get(f"number.{PREFIX}_current_limit").state == "11.0"
    await hass.services.async_call("switch", "turn_off", {"entity_id": f"switch.{PREFIX}_charging"}, blocking=True)
    assert hass.states.get(f"switch.{PREFIX}_charging").state == "off" and hass.states.get(f"sensor.{PREFIX}_status").state == "paused"
    client.set_result = b"\x02"
    with pytest.raises(HomeAssistantError) as err:
        await hass.services.async_call("switch", "turn_on", {"entity_id": f"switch.{PREFIX}_charging"}, blocking=True)
    assert err.value.translation_key == "rejected"


async def test_push_and_unavailable(hass, fake_client, config_entry):
    await setup(hass, config_entry)
    client = fake_client.instances[-1]
    client.deliver(box_frame(p.CMD_NOTIFY, tag_bytes({p.TAG_STATE: b"\x00"}), 240))
    await hass.async_block_till_done()
    assert hass.states.get(f"binary_sensor.{PREFIX}_vehicle").state == "off"
    client.on_disconnect(client, None, None, 7)
    await hass.async_block_till_done()
    assert hass.states.get(f"sensor.{PREFIX}_status").state == "unavailable"


async def test_bad_credentials_start_reauth(hass, fake_client, config_entry):
    config_entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    client = fake_client.instances[-1]
    client.on_connect(client, None, None, 5)
    await hass.async_block_till_done()
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())


async def test_outdated_keys_start_reauth(hass, fake_client, config_entry):
    await setup(hass, config_entry)
    client = fake_client.instances[-1]
    other = {k: (bytes([k + 50]) * 16, iv) for k, (_, iv) in KEYS.items()}
    for _ in range(10):
        client.deliver(box_frame(p.CMD_NOTIFY, b"\xc3\x00\x05", 240, keys=other))
    await hass.async_block_till_done()
    assert any(flow["context"]["source"] == "reauth" for flow in hass.config_entries.flow.async_progress())


@pytest.mark.parametrize("change", [{"keys": {}}, {"keys": {"16": ["zz", "00"]}}, {"keys": {"3": ["00" * 16, "00" * 16]}}, {"mqtt_user": None}])
async def test_corrupt_entry_asks_for_login(hass, fake_client, change):
    data = entry_data() | change
    if change.get("mqtt_user", "") is None:
        del data["mqtt_user"]
    entry = MockConfigEntry(domain=DOMAIN, title="Tomons EV Charger", unique_id="aa:bb:cc:dd:ee:ff", data=data)
    entry.add_to_hass(hass)
    assert not await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR


async def test_unload_and_diagnostics(hass, fake_client, config_entry):
    await setup(hass, config_entry)
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    text = str(diag)
    assert "secret-password" not in text and KEYS[16][0].hex() not in text and "0123456789abcdef" not in text
    assert diag["key_ids"] == list(range(16, 24)) and diag["state"]["power_w"] == 3325
    assert await hass.config_entries.async_unload(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.NOT_LOADED
