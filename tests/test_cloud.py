import base64
import hashlib
import json

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.tomons_wallbox import cloud
from custom_components.tomons_wallbox.const import API_BASE, RESPONSE_SECRET

USER_ID = "11111111-2222-3333-4444-555555555555"


def seal(obj: dict, fields: dict, timestamp: int = 1700000000) -> dict:
    key = hashlib.sha256(f"{USER_ID}:{RESPONSE_SECRET}".encode()).digest()
    iv = hashlib.md5(f"{USER_ID}:{timestamp}".encode()).digest()
    for name, value in fields.items():
        plain = json.dumps(value).encode()
        pad = 16 - len(plain) % 16
        enc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
        obj[name] = base64.b64encode(enc.update(plain + bytes([pad]) * pad) + enc.finalize()).decode()
    obj["_encryption"] = {"algorithm": "AES-256-CBC", "fields": list(fields), "timestamp": timestamp}
    return obj


def key_rows(first: int) -> list[dict]:
    return [{"key_id": i, "key": [i] * 16, "iv": [i + 1] * 16} for i in range(first, first + 8)]


def login_body(mqtt=None) -> dict:
    mqtt = mqtt or {"username": "user_x", "password": "pw", "broker": "mqtt://mqtt.example.com", "port": 1883}
    return {"code": 200, "data": seal({"token": "tok", "user": {"id": USER_ID}}, {"mqtt_credentials": mqtt})}


def device(auth_id="abcdef0123456789", groups=None) -> dict:
    groups = groups or {"original_keys": key_rows(0), "device_keys": key_rows(8), "network_keys": key_rows(16)}
    return seal({"auth_id": auth_id, "device_name": "Tomons EV Charger", "mac_address": "AA:BB:CC:DD:EE:FF", "keys_exists": True},
                {"communication_keys": groups})


async def test_fetch_account(hass, aioclient_mock):
    aioclient_mock.post(API_BASE + "auth/login", json=login_body())
    aioclient_mock.get(API_BASE + "device/list", json={"code": 200, "data": [device(), {"auth_id": "no-keys"}]})
    account = await cloud.fetch_account(async_get_clientsession(hass), " Me@Example.com ", "secret")
    assert (account.broker, account.port, account.mqtt_user) == ("mqtt.example.com", 1883, "user_x")
    assert len(account.devices) == 1
    dev = account.devices[0]
    assert sorted(dev.keys) == list(range(16, 24))  # manufacturer and device keys are not kept
    assert dev.keys[16] == (bytes([16]) * 16, bytes([17]) * 16)
    sent = aioclient_mock.mock_calls[0][2]
    assert sent["account"] == "me@example.com" and sent["password"] == hashlib.md5(b"secret").hexdigest()
    assert aioclient_mock.mock_calls[1][3]["Authorization"] == "Bearer tok"
    assert "pw" not in repr(account) and "\\x10" not in repr(dev)


async def test_wrong_password(hass, aioclient_mock):
    aioclient_mock.post(API_BASE + "auth/login", json={"code": 400, "message": "wrong"})
    with pytest.raises(cloud.InvalidAuth):
        await cloud.fetch_account(async_get_clientsession(hass), "a@b.c", "x")


@pytest.mark.parametrize("kwargs", [{"status": 500, "json": {}}, {"text": "<html>"}, {"json": []}, {"json": {"code": 200}}, {"exc": TimeoutError()}])
async def test_cloud_failures(hass, aioclient_mock, kwargs):
    aioclient_mock.post(API_BASE + "auth/login", **kwargs)
    with pytest.raises(cloud.CloudError) as err:
        await cloud.fetch_account(async_get_clientsession(hass), "a@b.c", "x")
    assert not isinstance(err.value, cloud.InvalidAuth)


@pytest.mark.parametrize("body", [
    {"code": 200, "data": {"token": "t", "user": {"id": USER_ID}, "mqtt_credentials": "AAAA", "_encryption": {"algorithm": "AES-256-CBC", "fields": ["mqtt_credentials"], "timestamp": 1}}},
    {"code": 200, "data": {"token": "t", "user": {"id": USER_ID}, "_encryption": {"algorithm": "ROT13", "fields": []}}},
    {"code": 200, "data": {"token": "t"}},
    login_body({"username": "u", "password": "p", "broker": "evil host/../x", "port": 1883}),
    login_body({"username": "u", "password": "p", "broker": "mqtt.example.com", "port": 99999}),
    login_body({"username": 5, "password": "p"}),
])
async def test_malformed_login(hass, aioclient_mock, body):
    aioclient_mock.post(API_BASE + "auth/login", json=body)
    with pytest.raises(cloud.CloudError):
        await cloud.fetch_account(async_get_clientsession(hass), "a@b.c", "x")


@pytest.mark.parametrize("groups", [
    {"network_keys": []},
    {"network_keys": [{"key_id": 16, "key": [1] * 15, "iv": [1] * 16}]},
    {"network_keys": [{"key_id": 3, "key": [1] * 16, "iv": [1] * 16}]},
    {"network_keys": key_rows(16) + key_rows(16)},
    {"network_keys": [{"key_id": 16, "key": "x", "iv": None}]},
    {"device_keys": []},
])
async def test_malformed_keys(hass, aioclient_mock, groups):
    aioclient_mock.post(API_BASE + "auth/login", json=login_body())
    aioclient_mock.get(API_BASE + "device/list", json={"code": 200, "data": [device(groups=groups)]})
    with pytest.raises(cloud.CloudError):
        await cloud.fetch_account(async_get_clientsession(hass), "a@b.c", "x")


async def test_auth_id_cannot_inject_topic(hass, aioclient_mock):
    aioclient_mock.post(API_BASE + "auth/login", json=login_body())
    aioclient_mock.get(API_BASE + "device/list", json={"code": 200, "data": [device(auth_id="abc/#"), device(auth_id="+")]})
    assert (await cloud.fetch_account(async_get_clientsession(hass), "a@b.c", "x")).devices == []
