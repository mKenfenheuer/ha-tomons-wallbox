"""One-time account access: login, device list and key retrieval.

Nothing here logs or returns the password, the session token or key material
in error messages.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import re
from dataclasses import dataclass, field
from typing import Any

import aiohttp
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import API_BASE, DEFAULT_BROKER, DEFAULT_PORT, RESPONSE_SECRET
from .protocol import KeyTable

MAX_RESPONSE_BYTES = 1024 * 1024
_HOST = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$")
_TOPIC_SEGMENT = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class CloudError(Exception):
    """Cloud request failed or returned unusable data."""


class InvalidAuth(CloudError):
    """Account or password rejected."""


@dataclass
class CloudDevice:
    auth_id: str
    name: str
    mac: str
    keys: KeyTable = field(repr=False)


@dataclass
class CloudAccount:
    mqtt_user: str = field(repr=False)
    mqtt_password: str = field(repr=False)
    broker: str
    port: int
    devices: list[CloudDevice]


def valid_host(host: str) -> bool:
    return bool(_HOST.match(host))


def _decrypt_fields(obj: dict[str, Any], user_id: str) -> dict[str, Any]:
    """Return the AES-256-CBC protected fields of an API object as parsed JSON."""
    meta = obj.get("_encryption")
    if not isinstance(meta, dict) or meta.get("algorithm") != "AES-256-CBC":
        raise CloudError("unsupported response encryption")
    fields = meta.get("fields")
    if not isinstance(fields, list):
        raise CloudError("malformed encryption metadata")
    key = hashlib.sha256(f"{user_id}:{RESPONSE_SECRET}".encode()).digest()
    iv = hashlib.md5(f"{user_id}:{meta.get('timestamp')}".encode(), usedforsecurity=False).digest()
    result = {}
    for name in fields:
        try:
            data = base64.b64decode(obj[name], validate=True)
            if not data or len(data) % 16:
                raise ValueError
            dec = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
            plain = dec.update(data) + dec.finalize()
            pad = plain[-1]
            if not 1 <= pad <= 16 or plain[-pad:] != bytes([pad]) * pad:
                raise ValueError
            result[name] = json.loads(plain[:-pad])
        except (KeyError, TypeError, ValueError, binascii.Error):
            # No "from err": the cause could carry decrypted bytes.
            raise CloudError("cannot decrypt a response field") from None
    return result


async def _call(session: aiohttp.ClientSession, method: str, path: str, **kwargs: Any) -> Any:
    try:
        async with session.request(
            method, API_BASE + path, timeout=aiohttp.ClientTimeout(total=20), allow_redirects=False, **kwargs
        ) as resp:
            status = resp.status
            raw = await resp.content.read(MAX_RESPONSE_BYTES + 1)
    except (aiohttp.ClientError, TimeoutError):
        raise CloudError(f"request {path} failed") from None
    if len(raw) > MAX_RESPONSE_BYTES:
        raise CloudError(f"{path}: response too large")
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise CloudError(f"{path}: HTTP {status}, no JSON object")
    if status in (401, 403) or (path == "auth/login" and status < 500 and body.get("code") != 200):
        raise InvalidAuth("login rejected")
    if status != 200 or body.get("code") != 200 or "data" not in body:
        raise CloudError(f"{path}: HTTP {status}, code {body.get('code')}")
    return body["data"]


def _network_keys(groups: Any) -> KeyTable:
    """Only the account network keys (16-23) are needed and kept."""
    rows = groups.get("network_keys") if isinstance(groups, dict) else None
    if not isinstance(rows, list):
        raise CloudError("device has no network keys")
    keys: KeyTable = {}
    for row in rows:
        try:
            key_id, key, iv = row["key_id"], bytes(row["key"]), bytes(row["iv"])
        except (KeyError, TypeError, ValueError):
            raise CloudError("malformed key entry") from None
        if type(key_id) is not int or not 16 <= key_id <= 23 or len(key) != 16 or len(iv) != 16 or key_id in keys:
            raise CloudError("malformed key entry")
        keys[key_id] = (key, iv)
    if not keys:
        raise CloudError("device has no network keys")
    return keys


async def fetch_account(session: aiohttp.ClientSession, email: str, password: str) -> CloudAccount:
    """Log in once and return MQTT credentials and the network keys of all devices."""
    login = await _call(session, "POST", "auth/login", json={
        "account": email.strip().lower(),
        "password": hashlib.md5(password.strip().encode(), usedforsecurity=False).hexdigest(),  # vendor wire format
        "login_type": "EMAIL",
    })
    try:
        user_id, token = login["user"]["id"], login["token"]
    except (KeyError, TypeError):
        raise CloudError("malformed login response") from None
    if not isinstance(user_id, str) or not isinstance(token, str):
        raise CloudError("malformed login response")
    mqtt = _decrypt_fields(login, user_id).get("mqtt_credentials")
    if not isinstance(mqtt, dict) or not isinstance(mqtt.get("username"), str) or not isinstance(mqtt.get("password"), str):
        raise CloudError("malformed MQTT credentials")
    broker = str(mqtt.get("broker") or DEFAULT_BROKER).removeprefix("mqtt://")
    try:
        port = int(mqtt.get("port") or DEFAULT_PORT)
    except (TypeError, ValueError):
        port = 0
    if not valid_host(broker) or not 1 <= port <= 65535:
        raise CloudError("malformed MQTT endpoint")

    items = await _call(session, "GET", "device/list", headers={"Authorization": f"Bearer {token}"})
    if not isinstance(items, list):
        raise CloudError("malformed device list")
    devices = []
    for item in items:
        if not isinstance(item, dict) or "communication_keys" not in item:
            continue
        auth_id = item.get("auth_id")
        if not isinstance(auth_id, str) or not _TOPIC_SEGMENT.match(auth_id):
            continue  # would otherwise end up in an MQTT topic
        keys = _network_keys(_decrypt_fields(item, user_id).get("communication_keys"))
        name = item.get("device_alias") or item.get("device_name") or "Tomons Wallbox"
        mac = item.get("mac_address") or ""
        devices.append(CloudDevice(auth_id=auth_id, name=str(name)[:64], mac=str(mac)[:17], keys=keys))
    return CloudAccount(mqtt_user=mqtt["username"], mqtt_password=mqtt["password"], broker=broker, port=port, devices=devices)
