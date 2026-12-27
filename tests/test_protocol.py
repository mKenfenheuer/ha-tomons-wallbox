import pytest

from custom_components.tomons_wallbox import protocol as p

from .conftest import KEYS, MEASUREMENT, box_frame


def test_roundtrip_read_and_write():
    frame = p.encode(p.CMD_READ, bytes.fromhex("c20a"), 70, KEYS)
    decoded = p.decode(frame, KEYS)
    assert (decoded.command, decoded.payload, decoded.sequence, decoded.control) == (p.CMD_READ, bytes.fromhex("c20a"), 70, 0x60)
    write = p.encode(p.CMD_SET, bytes.fromhex("c20a0258"), 71, KEYS, user_index=1)
    assert write[2] == 0x64 and write[9] == 1 and write[1] == len(write) - 2
    assert p.decode(write, KEYS).payload == bytes.fromhex("c20a0258")


def test_rtc_frame_strips_clock():
    assert p.decode(box_frame(p.CMD_SET_ACK, b"\x00", 80), KEYS).payload == b"\x00"


@pytest.mark.parametrize("position", [1, 4, 5, 6, 8, 12, 24])
def test_tampered_frame_is_rejected(position):
    frame = bytearray(p.encode(p.CMD_READ, bytes.fromhex("c300c302"), 70, KEYS))
    frame[position] ^= 0x01
    assert p.decode(bytes(frame), KEYS) is None


def test_wrong_or_missing_key_is_rejected():
    frame = p.encode(p.CMD_READ, b"\x2a", 70, KEYS)
    other = {k: (bytes([k + 1]) * 16, iv) for k, (_, iv) in KEYS.items()}
    assert p.decode(frame, other) is None
    assert p.decode(frame, {17: KEYS[17]}) is None


@pytest.mark.parametrize("raw", [b"", b"\xa5", b"\x00" * 25, b"\xa5\x17\x80" + b"\x00" * 22, b"\xa5" + b"\xff" * 300])
def test_garbage_is_rejected(raw):
    assert p.decode(raw, KEYS) is None


def test_encode_validates_input():
    with pytest.raises(p.ProtocolError):
        p.encode(p.CMD_READ, b"", 70, KEYS, key_id=3)
    with pytest.raises(p.ProtocolError):
        p.encode(p.CMD_READ, b"", 256, KEYS)
    with pytest.raises(p.ProtocolError):
        p.encode(p.CMD_READ, b"\x00" * 200, 70, KEYS)


def test_validate_keys():
    p.validate_keys(KEYS)
    for bad in ({}, {24: KEYS[16]}, {16: (b"short", b"x" * 16)}, {"16": KEYS[16]}):
        with pytest.raises(p.ProtocolError):
            p.validate_keys(bad)


def test_parse_tags_from_real_reply():
    data = bytes.fromhex("c30004c3020e") + MEASUREMENT + bytes.fromhex("c20a02582a10c3060402580640")
    tags = p.parse_tags(data)
    assert tags[p.TAG_STATE] == b"\x04" and tags[p.TAG_MEASUREMENT] == MEASUREMENT and tags[p.TAG_CURRENT_RANGE] == bytes.fromhex("02580640")
    assert p.parse_tags(data[:-2]).keys() == {p.TAG_STATE, p.TAG_MEASUREMENT, p.TAG_CURRENT_LIMIT, p.TAG_TEMPERATURE}
    assert p.parse_tags(b"\xc3") == {}


def test_state_update():
    state = p.State()
    assert state.update({p.TAG_STATE: b"\x04", p.TAG_MEASUREMENT: MEASUREMENT, p.TAG_CURRENT_LIMIT: b"\x02\x58",
                         p.TAG_TEMPERATURE: b"\x85", p.TAG_CURRENT_RANGE: bytes.fromhex("02580640")})
    assert state.status == "charging"
    assert (state.power_w, state.voltage_v, state.current_a) == (3325, 384.3, 5.01)
    assert (state.session_seconds, state.session_energy_kwh) == (389, 0.354)
    assert (state.current_limit_a, state.min_current_a, state.max_current_a, state.temperature_c) == (6.0, 6.0, 16.0, -5)


def test_state_ignores_implausible_values():
    state = p.State()
    bad_measurement = bytes.fromhex("0400018 5ffff0f0301f500000162".replace(" ", ""))
    state.update({p.TAG_MEASUREMENT: bad_measurement, p.TAG_STATE: b"\x09", p.TAG_CURRENT_LIMIT: b"\xff\xff",
                             p.TAG_CURRENT_RANGE: bytes.fromhex("06400258"), p.TAG_TEMPERATURE: b"", 0xC399: b"\x01"})
    assert state.power_w is None and state.work_state is None and state.current_limit_a is None and state.max_current_a is None


def test_metadata_and_long_frames():
    meta = p.parse_metadata(bytes.fromhex("00" "1081" "2b98" "c20aa1" "c210a7" "c30187" "0000"))
    assert meta == {0x10: 0x81, 0x2B: 0x98, 0xC20A: 0xA1, 0xC210: 0xA7, 0xC301: 0x87}
    assert p.parse_metadata(b"\xf0\x10\x81") == {}
    assert p.is_readable(0xA1) and not p.is_readable(0x98)
    lengths = p.lengths_from_metadata(meta)
    assert lengths[0x10] == 2 and lengths[0xC210] is None and lengths[0xC301] == 4
    tags = p.parse_tags(bytes.fromhex("10" "00f4" "c210" "05" "0013001600" "c20a" "0258"), lengths)
    assert tags == {0x10: b"\x00\xf4", 0xC210: bytes.fromhex("0013001600"), 0xC20A: b"\x02\x58"}
    assert p.parse_tags(bytes.fromhex("99" "01"), lengths) == {}  # unknown tag stops the parser


def test_settings_state():
    state = p.State()
    state.update({p.TAG_CHARGE_MODE: b"\x03", p.TAG_SCHEDULE: bytes.fromhex("0013001600"), p.TAG_OVERVOLTAGE: bytes.fromhex("000a8c"),
                  p.TAG_UNDERVOLTAGE: bytes.fromhex("010384"), p.TAG_PHASE_WARNING: b"\x01"})
    assert state.charge_mode == "energy_limit" and state.schedule == (19, 0, 22, 0)
    assert state.overvoltage_v is None and state.undervoltage_v == 90 and state.warnings == {p.TAG_PHASE_WARNING: True}
    state.update({p.TAG_CHARGE_MODE: b"\x09", p.TAG_SCHEDULE: bytes.fromhex("0018001600")})  # invalid: kept as before
    assert state.charge_mode == "energy_limit" and state.schedule == (19, 0, 22, 0)


def test_frame_without_padding_block():
    """The wallbox sends no padding when command, clock and payload fill the blocks exactly."""
    keys = {16: (bytes(range(16)), bytes(range(16, 32)))}
    body = bytes([p.CMD_READ_REPLY]) + b"\x6b\x31\x46\x25" + bytes(27)
    key, iv = p.derive(*keys[16], 0x1234)
    frame = bytearray(bytes([0xA5, 0, 0x68, 70]) + p.crc16(body).to_bytes(2, "big") + b"\x12\x34\x10" + p._aes(key, iv, body, True))
    frame[1] = len(frame) - 2
    decoded = p.decode(bytes(frame), keys)
    assert decoded is not None and decoded.command == p.CMD_READ_REPLY and decoded.payload == bytes(27)
    frame[4] ^= 1  # wrong checksum
    assert p.decode(bytes(frame), keys) is None
