"""Shared fixtures: a fake MQTT client that plays the wallbox."""
from __future__ import annotations

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.tomons_wallbox import hub as hub_module
from custom_components.tomons_wallbox import protocol as p
from custom_components.tomons_wallbox.const import DOMAIN

AUTH_ID = "0123456789abcdef0123456789abcdef"
MAC = "AA:BB:CC:DD:EE:FF"
KEYS: p.KeyTable = {i: (bytes([i]) * 16, bytes([i + 100]) * 16) for i in range(16, 24)}
# Tag values as reported by a real wallbox while charging (no secrets).
MEASUREMENT = bytes.fromhex("040001850cfd0f0301f500000162")
DEFAULT_TAGS = {
    p.TAG_STATE: b"\x04", p.TAG_MEASUREMENT: MEASUREMENT, p.TAG_CURRENT_LIMIT: b"\x02\x58",
    p.TAG_TEMPERATURE: b"\x10", p.TAG_CURRENT_RANGE: bytes.fromhex("02580640"),
}
# Settings and statistics as read from a real wallbox.
SLOW_TAGS = {
    p.TAG_CHARGE_MODE: b"\x04", p.TAG_ENERGY_LIMIT: b"\x00\x0c", p.TAG_DELAY: b"\x00\xb4",
    p.TAG_SCHEDULE: bytes.fromhex("0013001600"), p.TAG_OVERVOLTAGE: bytes.fromhex("010a8c"),
    p.TAG_UNDERVOLTAGE: bytes.fromhex("010384"), p.TAG_OVERCURRENT: bytes.fromhex("010320"),
    p.TAG_CONTACTOR_WARNING: b"\x01", p.TAG_GROUND_WARNING: b"\x00", p.TAG_PHASE_WARNING: b"\x01",
    p.TAG_LOCK: b"\x01", p.TAG_ALARMS: b"\x00", p.TAG_WIFI: b"\x05MyNet\x00\x0a\x00\x00\x05",
    p.TAG_PRODUCT: bytes.fromhex("00500010"), p.TAG_VARIANT: bytes.fromhex("c0200110"),
    p.TAG_HARDWARE: b"\x01\x00\x00", p.TAG_FIRMWARE: b"\x01\x06\x02", 0xC314: b"\x00",
}
# Descriptor bytes as the wallbox reports them (type in the low nibble, access above).
DESCRIPTORS = {
    p.TAG_STATE: 0x40, p.TAG_MEASUREMENT: 0x87, p.TAG_CURRENT_LIMIT: 0xA1, p.TAG_TEMPERATURE: 0x40,
    p.TAG_CURRENT_RANGE: 0x87, p.TAG_CHARGE_MODE: 0xA0, p.TAG_ENERGY_LIMIT: 0xA1, p.TAG_DELAY: 0xA1,
    p.TAG_SCHEDULE: 0xA7, p.TAG_OVERVOLTAGE: 0xA7, p.TAG_UNDERVOLTAGE: 0xA7, p.TAG_OVERCURRENT: 0xA7,
    p.TAG_CONTACTOR_WARNING: 0xA5, p.TAG_GROUND_WARNING: 0xA5, p.TAG_PHASE_WARNING: 0xA5, p.TAG_LOCK: 0xA5,
    p.TAG_ALARMS: 0x87, p.TAG_WIFI: 0x87, p.TAG_PRODUCT: 0x82, p.TAG_VARIANT: 0x82, p.TAG_HARDWARE: 0x87,
    p.TAG_FIRMWARE: 0x87, 0xC314: 0xA0, p.TAG_CHARGE: 0xA0, 0x2B: 0x98, p.TAG_EVENT_LOG: 0xA7,
}
WIDTHS = p.lengths_from_metadata(DESCRIPTORS)


def tag_bytes(tags: dict[int, bytes]) -> bytes:
    out = b""
    for tag, value in tags.items():
        fixed = tag in p.FIXED_LENGTH or WIDTHS.get(tag) is not None
        out += p.encode_tag(tag) + (b"" if fixed else bytes([len(value)])) + value
    return out


def box_frame(command: int, payload: bytes, sequence: int, key_id: int = 18, keys: p.KeyTable = KEYS) -> bytes:
    """A frame as the wallbox sends it: control 0x68 with four RTC bytes."""
    frame = bytearray(p.encode(command, b"\x6b\x31\x46\x25" + payload, sequence, keys, key_id))
    frame[2] = 0x68
    return bytes(frame)


class _Message:
    def __init__(self, topic: str, payload: bytes) -> None:
        self.topic, self.payload = topic, payload


class FakeClient:
    """Stands in for paho. Answers reads and writes like the wallbox."""

    instances: list["FakeClient"] = []

    def __init__(self, *args, **kwargs) -> None:
        self.tags = {**DEFAULT_TAGS, **SLOW_TAGS}
        self.metadata = True
        self.reads: list[list[int]] = []
        self.connect_code = 0
        self.answer = True
        self.set_result = b"\x00"
        self.writes: list[tuple[int, bytes, int]] = []  # (tag, value, control)
        self.published: list[tuple[str, bytes]] = []
        self.credentials = None
        self.tls_context = None
        self.on_connect = self.on_disconnect = self.on_message = None
        FakeClient.instances.append(self)

    def username_pw_set(self, user, password): self.credentials = (user, password)
    def reconnect_delay_set(self, **kwargs): pass
    def tls_set_context(self, context): self.tls_context = context
    def connect_async(self, host, port, keepalive=60): self.endpoint = (host, port)
    def loop_start(self): self.on_connect(self, None, None, self.connect_code)
    def loop_stop(self): pass
    def disconnect(self): pass
    def subscribe(self, topic, qos=0): self.subscribed = topic

    def deliver(self, payload: bytes, suffix: str = "send") -> None:
        self.on_message(self, None, _Message(f"device/{AUTH_ID}/{suffix}", payload))

    def publish(self, topic, payload, qos=0):
        self.published.append((topic, payload))
        frame = p.decode(payload, KEYS)
        if frame is None or not self.answer or not topic.endswith("/receive"):
            return
        if frame.command == p.CMD_READ:
            wanted = list(p.parse_tags(frame.payload, {tag: 0 for tag in DESCRIPTORS}))
            self.reads.append(wanted)
            if any(tag not in self.tags for tag in wanted):
                self.deliver(box_frame(p.CMD_READ_REPLY, b"\xf0", frame.sequence))
            else:
                self.deliver(box_frame(p.CMD_READ_REPLY, b"\x00" + tag_bytes({t: self.tags[t] for t in wanted}), frame.sequence))
        elif frame.command == p.CMD_METADATA and self.metadata:
            pairs = b"".join(p.encode_tag(tag) + bytes([desc]) for tag, desc in DESCRIPTORS.items())
            self.deliver(box_frame(p.CMD_METADATA_REPLY, b"\x00" + pairs + b"\x00\x00", frame.sequence))
        elif frame.command == p.CMD_SET:
            tags = p.parse_tags(frame.payload, WIDTHS)
            for tag, value in tags.items():
                self.writes.append((tag, value, frame.control))
                if self.set_result == b"\x00" and tag != p.TAG_CHARGE:
                    self.tags[tag] = value
                if self.set_result == b"\x00" and tag == p.TAG_CHARGE:
                    self.tags[p.TAG_STATE] = b"\x04" if value == b"\x01" else b"\x05"
            self.deliver(box_frame(p.CMD_SET_ACK, self.set_result, frame.sequence))


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
def fake_client(monkeypatch) -> type[FakeClient]:
    FakeClient.instances = []
    monkeypatch.setattr(hub_module.mqtt, "Client", FakeClient)
    return FakeClient


def entry_data() -> dict:
    return {
        "auth_id": AUTH_ID, "name": "Tomons EV Charger", "mac": MAC,
        "keys": {str(k): [key.hex(), iv.hex()] for k, (key, iv) in KEYS.items()},
        "mqtt_user": "user_x", "mqtt_password": "secret-password", "broker": "mqtt.example.com", "port": 1883,
    }


@pytest.fixture
def config_entry() -> MockConfigEntry:
    return MockConfigEntry(domain=DOMAIN, title="Tomons EV Charger", unique_id="aa:bb:cc:dd:ee:ff", data=entry_data())
