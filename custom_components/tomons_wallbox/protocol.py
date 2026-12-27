"""Frame codec and tag parser for Tomons / Inateck wallboxes (no I/O)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

CMD_SET, CMD_SET_ACK = 0x50, 0x51
CMD_READ, CMD_READ_REPLY = 0x52, 0x53
CMD_NOTIFY = 0x56

TAG_STATE = 0xC300
TAG_MEASUREMENT = 0xC302
TAG_CURRENT_LIMIT = 0xC20A
TAG_CHARGE = 0xC20F
TAG_TEMPERATURE = 0x2A
TAG_CURRENT_RANGE = 0xC306

# Tags with a fixed value length; all others carry a length byte.
FIXED_LENGTH = {
    0xC300: 1, 0xC20A: 2, 0xC20F: 1, 0x2A: 1, 0xC314: 1, 0xC315: 1, 0xC30B: 1,
    0xC211: 2, 0xC212: 2, 0xC301: 4, 0xC217: 1, 0xC218: 1, 0xC216: 1, 0xC10D: 4,
}
WORK_STATES = ("unplugged", "plugged", "fault", "waiting", "charging", "paused", "complete", "charge_error")
STATE_UNPLUGGED, STATE_PLUGGED, STATE_WAITING, STATE_CHARGING, STATE_PAUSED = 0, 1, 3, 4, 5

MAX_FRAME = 193
# Plausibility limits; values outside are dropped instead of shown.
MAX_POWER_W = 25000
MAX_VOLTAGE_DV = 5000
MAX_CURRENT_CA = 4000

KeyTable = dict[int, tuple[bytes, bytes]]


class ProtocolError(ValueError):
    """Invalid key material or request."""


def validate_keys(keys: KeyTable) -> None:
    if not keys:
        raise ProtocolError("no keys")
    for key_id, material in keys.items():
        if type(key_id) is not int or not 0 <= key_id <= 23:
            raise ProtocolError("invalid key id")
        if len(material) != 2 or any(not isinstance(m, bytes) or len(m) != 16 for m in material):
            raise ProtocolError("key and IV must be 16 bytes each")


def _rol(value: int, count: int) -> int:
    count &= 7
    return ((value << count) | (value >> ((8 - count) & 7))) & 255


def derive(key: bytes, iv: bytes, nonce: int) -> tuple[bytes, bytes]:
    """Derive the per-frame AES key and IV from base material and nonce."""
    r = (nonce >> 8, nonce & 255)
    m = [_rol((r[i & 1] ^ (i * 0x5A)) & 255, i & 3) ^ r[1 - (i & 1)] for i in range(16)]
    return (
        bytes(_rol(key[i] ^ m[i], (m[i] + i) & 7) ^ m[(i + 7) & 15] for i in range(16)),
        bytes(_rol(iv[i] ^ m[15 - i], (m[15 - i] + i) & 7) ^ m[(i + 11) & 15] for i in range(16)),
    )


def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for value in data:
        crc ^= value
        for _ in range(8):
            crc = (crc >> 1) ^ (0xA001 if crc & 1 else 0)
    return crc


def _aes(key: bytes, iv: bytes, data: bytes, encrypt: bool) -> bytes:
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    op = cipher.encryptor() if encrypt else cipher.decryptor()
    return op.update(data) + op.finalize()


@dataclass(frozen=True)
class Frame:
    sequence: int
    control: int
    key_id: int
    command: int
    payload: bytes


def is_application_frame(frame: bytes) -> bool:
    """True for encrypted application frames (not transport wrappers or acks)."""
    return 25 <= len(frame) <= MAX_FRAME and frame[0] == 0xA5 and frame[1] < 0xC0 and (frame[2] & 0xE0) == 0x60


def decode(frame: bytes, keys: KeyTable) -> Frame | None:
    """Decrypt and verify one frame. Returns None unless padding and CRC are valid."""
    if not is_application_frame(frame) or frame[1] != len(frame) - 2:
        return None
    offset = 10 if frame[2] & 0x04 else 9
    if (len(frame) - offset) % 16 or frame[8] not in keys:
        return None
    key, iv = derive(*keys[frame[8]], (frame[6] << 8) | frame[7])
    plain = _aes(key, iv, frame[offset:], False)
    pad = plain[-1]
    if not 1 <= pad <= 16 or plain[-pad:] != bytes([pad]) * pad:
        return None
    body = plain[:-pad]
    start = 5 if frame[2] & 0x08 else 1  # 0x08: four RTC bytes follow the command
    if len(body) < start or crc16(body).to_bytes(2, "big") != frame[4:6]:
        return None
    return Frame(frame[3], frame[2], frame[8], body[0], body[start:])


def encode(command: int, payload: bytes, sequence: int, keys: KeyTable, key_id: int = 16,
           user_index: int | None = None) -> bytes:
    if key_id not in keys:
        raise ProtocolError("key not available")
    if not 0 <= command <= 255 or not 0 <= sequence <= 255:
        raise ProtocolError("command or sequence out of range")
    if user_index is not None and not 0 <= user_index <= 255:
        raise ProtocolError("user index out of range")
    body = bytes([command]) + payload
    nonce = int.from_bytes(os.urandom(2), "big")
    key, iv = derive(*keys[key_id], nonce)
    pad = 16 - len(body) % 16
    cipher = _aes(key, iv, body + bytes([pad]) * pad, True)
    head = bytes([0xA5, 0, 0x64 if user_index is not None else 0x60, sequence])
    head += crc16(body).to_bytes(2, "big") + nonce.to_bytes(2, "big") + bytes([key_id])
    if user_index is not None:
        head += bytes([user_index])
    frame = bytearray(head + cipher)
    if len(frame) > MAX_FRAME:
        raise ProtocolError("payload too long")
    frame[1] = len(frame) - 2
    return bytes(frame)


def encode_tag(tag: int) -> bytes:
    return bytes([tag]) if tag < 0xC0 else tag.to_bytes(2, "big")


def parse_tags(data: bytes) -> dict[int, bytes]:
    """Parse a tag stream. Stops at the first truncated or malformed entry."""
    tags: dict[int, bytes] = {}
    pos = 0
    while pos < len(data):
        tag = data[pos]
        pos += 1
        if tag >= 0xC0:
            if pos >= len(data):
                break
            tag = (tag << 8) | data[pos]
            pos += 1
        length = FIXED_LENGTH.get(tag)
        if length is None:
            if pos >= len(data):
                break
            length = data[pos]
            pos += 1
        if pos + length > len(data):
            break
        tags[tag] = data[pos:pos + length]
        pos += length
    return tags


@dataclass
class State:
    """Decoded wallbox state. None means: not reported yet."""
    work_state: int | None = None
    power_w: int | None = None
    voltage_v: float | None = None
    current_a: float | None = None
    session_energy_kwh: float | None = None
    session_seconds: int | None = None
    current_limit_a: float | None = None
    temperature_c: int | None = None
    min_current_a: float | None = None
    max_current_a: float | None = None
    raw: dict[int, str] = field(default_factory=dict)

    @property
    def status(self) -> str | None:
        if self.work_state is None or self.work_state >= len(WORK_STATES):
            return None
        return WORK_STATES[self.work_state]

    def update(self, tags: dict[int, bytes]) -> bool:
        """Apply reported tags. Implausible values are ignored. Returns True on change."""
        changed = False
        for tag, value in tags.items():
            self.raw[tag] = value.hex()
            if tag == TAG_STATE and len(value) == 1 and (value[0] & 127) < len(WORK_STATES):
                self.work_state = value[0] & 127
            elif tag == TAG_MEASUREMENT and len(value) in (14, 22):
                long = len(value) == 22
                state = value[0] & 127
                power = int.from_bytes(value[4:6], "big")
                voltage = int.from_bytes(value[6:8], "big")
                if long:
                    voltage = max(voltage, int.from_bytes(value[8:10], "big"), int.from_bytes(value[10:12], "big"))
                current = int.from_bytes(value[12:14] if long else value[8:10], "big")
                if state >= len(WORK_STATES) or power > MAX_POWER_W or voltage > MAX_VOLTAGE_DV or current > MAX_CURRENT_CA:
                    continue
                self.session_seconds = int.from_bytes(value[1:4], "big")
                self.power_w = power
                self.voltage_v = voltage / 10
                self.current_a = current / 100
                self.session_energy_kwh = int.from_bytes(value[18:22] if long else value[10:14], "big") / 1000
                if TAG_STATE not in tags:
                    self.work_state = state
            elif tag == TAG_CURRENT_LIMIT and len(value) == 2 and int.from_bytes(value, "big") <= MAX_CURRENT_CA:
                self.current_limit_a = int.from_bytes(value, "big") / 100
            elif tag == TAG_TEMPERATURE and len(value) == 1:
                self.temperature_c = -(value[0] & 127) if value[0] & 128 else value[0]
            elif tag == TAG_CURRENT_RANGE and len(value) == 4:
                low, high = int.from_bytes(value[0:2], "big"), int.from_bytes(value[2:4], "big")
                if not 0 < low <= high <= MAX_CURRENT_CA:
                    continue
                self.min_current_a, self.max_current_a = low / 100, high / 100
            else:
                continue
            changed = True
        return changed
