"""Frame codec and tag parser for Tomons / Inateck wallboxes (no I/O)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

CMD_SET, CMD_SET_ACK = 0x50, 0x51
CMD_READ, CMD_READ_REPLY = 0x52, 0x53
CMD_METADATA, CMD_METADATA_REPLY = 0x54, 0x55
CMD_NOTIFY = 0x56

TAG_STATE = 0xC300
TAG_MEASUREMENT = 0xC302
TAG_CURRENT_LIMIT = 0xC20A
TAG_CHARGE = 0xC20F
TAG_TEMPERATURE = 0x2A
TAG_CURRENT_RANGE = 0xC306
TAG_PRODUCT = 0xC104
TAG_VARIANT = 0xC105
TAG_HARDWARE = 0xC106
TAG_FIRMWARE = 0xC107
TAG_ENERGY_HOURS = 0xC303
TAG_ENERGY_DAYS = 0xC304
TAG_ENERGY_MONTHS = 0xC305
TAG_LOCK = 0xC315
TAG_ALARMS = 0xC30A
TAG_OFFERED_CURRENTS = 0xC310
TAG_WIFI = 0xC311
TAG_CHARGE_MODE = 0xC30B
TAG_SCHEDULE = 0xC210
TAG_ENERGY_LIMIT = 0xC211
TAG_DELAY = 0xC212
TAG_OVERVOLTAGE = 0xC213
TAG_UNDERVOLTAGE = 0xC214
TAG_OVERCURRENT = 0xC215
TAG_CONTACTOR_WARNING = 0xC216
TAG_GROUND_WARNING = 0xC217
TAG_PHASE_WARNING = 0xC218
WARNING_TAGS = (TAG_CONTACTOR_WARNING, TAG_GROUND_WARNING, TAG_PHASE_WARNING)
TAG_EVENT_LOG = 0xC309

# Value width by descriptor type (low four bits). None: length-prefixed.
# Observed on firmware 1.6.2: both dword and qword values are four bytes long.
TYPE_WIDTH = {0: 1, 1: 2, 2: 4, 3: 4, 4: 1, 5: 1, 6: 4, 7: None, 8: None}
TYPE_NAMES = {0: "hex", 1: "word", 2: "dword", 3: "qword", 4: "percent", 5: "bool", 6: "float", 7: "array", 8: "string"}
ACCESS_WRITE_ONLY = 1

# Tags with a fixed value length; all others carry a length byte.
FIXED_LENGTH = {
    0xC300: 1, 0xC20A: 2, 0xC20F: 1, 0x2A: 1, 0xC314: 1, 0xC315: 1, 0xC30B: 1,
    0xC211: 2, 0xC212: 2, 0xC301: 4, 0xC217: 1, 0xC218: 1, 0xC216: 1, 0xC10D: 4,
}
WORK_STATES = ("unplugged", "plugged", "fault", "waiting", "charging", "paused", "complete", "charge_error")
# Charge modes, value 1 to 4 on the wire.
CHARGE_MODES = ("immediate", "scheduled", "energy_limit", "delayed")
STATE_UNPLUGGED, STATE_PLUGGED, STATE_WAITING, STATE_CHARGING, STATE_PAUSED = 0, 1, 3, 4, 5

MAX_FRAME = 193
MAX_LONG_FRAME = 1024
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


def _layout(frame: bytes) -> tuple[int, int] | None:
    """Return (header shift, declared length ok) for short and long frames."""
    if len(frame) < 25 or frame[0] != 0xA5:
        return None
    if frame[1] < 0xC0:  # one length byte
        return (0, 1) if len(frame) <= MAX_FRAME and frame[1] == len(frame) - 2 else (0, 0)
    declared = ((frame[1] & 0x3F) << 8) | frame[2]  # two length bytes, header moves by one
    return (1, 1) if len(frame) <= MAX_LONG_FRAME and declared == len(frame) - 3 else (1, 0)


def is_application_frame(frame: bytes) -> bool:
    """True for encrypted application frames (not transport wrappers or acks)."""
    layout = _layout(frame)
    return layout is not None and (frame[2 + layout[0]] & 0xE0) == 0x60


def decode(frame: bytes, keys: KeyTable) -> Frame | None:
    """Decrypt and verify one frame. Returns None unless padding and CRC are valid."""
    layout = _layout(frame)
    if layout is None or not layout[1]:
        return None
    s = layout[0]
    control, sequence, key_id = frame[2 + s], frame[3 + s], frame[8 + s]
    if (control & 0xE0) != 0x60:
        return None
    offset = (10 if control & 0x04 else 9) + s
    if len(frame) <= offset or (len(frame) - offset) % 16 or key_id not in keys:
        return None
    key, iv = derive(*keys[key_id], (frame[6 + s] << 8) | frame[7 + s])
    plain = _aes(key, iv, frame[offset:], False)
    pad = plain[-1]
    start = 5 if control & 0x08 else 1  # 0x08: four RTC bytes follow the command
    candidates = [plain[:-pad]] if 1 <= pad <= 16 and plain[-pad:] == bytes([pad]) * pad else []
    candidates.append(plain)  # the wallbox adds no padding when the body fills its blocks exactly
    for body in candidates:
        if len(body) >= start and crc16(body).to_bytes(2, "big") == frame[4 + s:6 + s]:
            return Frame(sequence, control, key_id, body[0], body[start:])
    return None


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


def parse_tags(data: bytes, lengths: dict[int, int | None] | None = None) -> dict[int, bytes]:
    """Parse a tag stream. `lengths` maps tags to a fixed width, or None for a
    length prefix. Stops at the first unknown, truncated or malformed entry."""
    table = FIXED_LENGTH if lengths is None else lengths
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
        if lengths is not None and tag not in table:
            break
        length = table.get(tag)
        if length is None:
            if pos >= len(data):
                break
            length = data[pos]
            pos += 1
            if length >= 0xC0:  # two-byte length
                if pos >= len(data):
                    break
                length = ((length & 0x3F) << 8) | data[pos]
                pos += 1
        if pos + length > len(data):
            break
        tags[tag] = data[pos:pos + length]
        pos += length
    return tags


def parse_metadata(payload: bytes) -> dict[int, int]:
    """Supported tags and their descriptor byte from a metadata reply."""
    result: dict[int, int] = {}
    if payload[:1] != b"\x00":
        return result
    pos = 1
    while pos < len(payload):
        tag = payload[pos]
        pos += 1
        if tag == 0:  # padding
            break
        if tag >= 0xC0:
            if pos >= len(payload):
                break
            tag = (tag << 8) | payload[pos]
            pos += 1
        if pos >= len(payload):
            break
        result[tag] = payload[pos]
        pos += 1
    return result


def lengths_from_metadata(metadata: dict[int, int]) -> dict[int, int | None]:
    """Value widths for parse_tags. Known tags keep their verified width."""
    table: dict[int, int | None] = {tag: TYPE_WIDTH.get(desc & 15) for tag, desc in metadata.items()}
    table.update(FIXED_LENGTH)
    for tag in (TAG_MEASUREMENT, TAG_CURRENT_RANGE, TAG_ENERGY_HOURS, TAG_ENERGY_DAYS, TAG_ENERGY_MONTHS):
        table[tag] = None
    return table


def is_readable(descriptor: int) -> bool:
    return (descriptor >> 4) & 3 != ACCESS_WRITE_ONLY


def _version(value: bytes) -> str | None:
    return ".".join(str(b) for b in value) if value else None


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
    total_energy_kwh: float | None = None
    energy_months_wh: list[int] | None = None   # index 0 = January
    energy_days_wh: list[int] | None = None     # index 0 = first day of the month
    energy_hours_wh: list[int] | None = None    # index 0 = hour 0 of today
    locked: bool | None = None
    alarm_count: int | None = None
    offered_currents_a: list[float] | None = None
    wifi_ssid: str | None = None
    ip_address: str | None = None
    charge_mode: str | None = None
    energy_limit_kwh: int | None = None
    delay_minutes: int | None = None
    schedule: tuple[int, int, int, int] | None = None  # start hour, minute, end hour, minute
    schedule_flag: int = 0                             # first byte of the schedule, meaning unknown
    overvoltage_v: float | None = None
    undervoltage_v: float | None = None
    overcurrent_a: float | None = None
    warnings: dict[int, bool] = field(default_factory=dict)
    product: str | None = None
    variant: str | None = None
    hardware_version: str | None = None
    firmware_version: str | None = None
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
            previous = self.raw.get(tag)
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
            elif tag == TAG_ENERGY_HOURS and len(value) == 52:
                # Four bytes total, then two bytes per hour of the current day.
                self.total_energy_kwh = int.from_bytes(value[0:4], "big") / 1000
                self.energy_hours_wh = [int.from_bytes(value[4 + 2 * i:6 + 2 * i], "big") for i in range(24)]
            elif tag == TAG_ENERGY_DAYS and len(value) == 97:
                # Four bytes total, then three bytes per day of the current month.
                self.energy_days_wh = [int.from_bytes(value[4 + 3 * i:7 + 3 * i], "big") for i in range(31)]
            elif tag == TAG_ENERGY_MONTHS and len(value) == 52:
                # Four bytes total, then four bytes per month of the current year.
                self.energy_months_wh = [int.from_bytes(value[4 + 4 * i:8 + 4 * i], "big") for i in range(12)]
            elif tag == TAG_LOCK and len(value) == 1:
                self.locked = value[0] != 0
            elif tag == TAG_ALARMS and len(value) >= 1:
                self.alarm_count = value[0]
            elif tag == TAG_OFFERED_CURRENTS and len(value) >= 1 and len(value) == 1 + 2 * value[0]:
                self.offered_currents_a = [int.from_bytes(value[1 + 2 * i:3 + 2 * i], "big") / 100 for i in range(value[0])]
            elif tag == TAG_WIFI and len(value) >= 1 and len(value) >= 1 + value[0]:
                # Length-prefixed SSID, a zero byte, then the IPv4 address.
                self.wifi_ssid = value[1:1 + value[0]].decode("utf-8", "replace") or None
                rest = value[1 + value[0]:]
                self.ip_address = ".".join(str(b) for b in rest[1:5]) if len(rest) >= 5 and any(rest[1:5]) else None
            elif tag == TAG_CHARGE_MODE and len(value) == 1 and 1 <= value[0] <= len(CHARGE_MODES):
                self.charge_mode = CHARGE_MODES[value[0] - 1]
            elif tag == TAG_ENERGY_LIMIT and len(value) == 2:
                self.energy_limit_kwh = int.from_bytes(value, "big")
            elif tag == TAG_DELAY and len(value) == 2:
                self.delay_minutes = int.from_bytes(value, "big")
            elif tag == TAG_SCHEDULE and len(value) == 5 and value[1] < 24 and value[2] < 60 and value[3] < 24 and value[4] < 60:
                self.schedule_flag = value[0]
                self.schedule = (value[1], value[2], value[3], value[4])
            elif tag in (TAG_OVERVOLTAGE, TAG_UNDERVOLTAGE, TAG_OVERCURRENT) and len(value) == 3:
                # Enable byte, then the threshold. A disabled warning reports no threshold.
                number = int.from_bytes(value[1:], "big") if value[0] else None
                if tag == TAG_OVERVOLTAGE:
                    self.overvoltage_v = None if number is None else number / 10
                elif tag == TAG_UNDERVOLTAGE:
                    self.undervoltage_v = None if number is None else number / 10
                else:
                    self.overcurrent_a = None if number is None else number / 100
            elif tag in WARNING_TAGS and len(value) == 1:
                self.warnings[tag] = value[0] != 0
            elif tag == TAG_PRODUCT and len(value) == 4:
                self.product = value.hex().upper().lstrip("0") or None
            elif tag == TAG_VARIANT and len(value) == 4:
                self.variant = value.hex().upper()
            elif tag == TAG_HARDWARE:
                self.hardware_version = _version(value)
            elif tag == TAG_FIRMWARE:
                self.firmware_version = _version(value)
            else:
                # Unknown meaning: kept in `raw` only.
                changed = changed or previous != value.hex()
                continue
            changed = True
        return changed
