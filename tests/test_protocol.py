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
    assert not state.update({p.TAG_MEASUREMENT: bad_measurement, p.TAG_STATE: b"\x09", p.TAG_CURRENT_LIMIT: b"\xff\xff",
                             p.TAG_CURRENT_RANGE: bytes.fromhex("06400258"), p.TAG_TEMPERATURE: b"", 0xC399: b"\x01"})
    assert state.power_w is None and state.work_state is None and state.current_limit_a is None and state.max_current_a is None
