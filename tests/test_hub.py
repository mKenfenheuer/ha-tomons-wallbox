import asyncio

import pytest

from custom_components.tomons_wallbox import protocol as p
from custom_components.tomons_wallbox.hub import Hub, WallboxError

from .conftest import AUTH_ID, KEYS, box_frame, tag_bytes


async def make_hub(fake_client, **changes) -> tuple[Hub, object]:
    hub = Hub(asyncio.get_running_loop(), "mqtt.example.com", 1883, "user", "pw", AUTH_ID, KEYS)
    client = fake_client.instances[-1]
    for name, value in changes.items():
        setattr(client, name, value)
    hub.start()
    await asyncio.sleep(0)
    return hub, client


async def test_poll_and_topics(fake_client):
    hub, client = await make_hub(fake_client)
    assert hub.connected and client.subscribed == f"device/{AUTH_ID}/send" and client.credentials == ("user", "pw")
    await hub.poll()
    topic, payload = client.published[0]
    assert topic == f"device/{AUTH_ID}/receive" and 64 <= payload[3] <= 223 and payload[2] == 0x60
    assert hub.state.status == "charging" and hub.state.power_w == 3325 and hub.available


async def test_sequence_stays_in_mqtt_range(fake_client):
    hub, client = await make_hub(fake_client)
    for _ in range(200):
        await hub.poll()
    assert {payload[3] for _, payload in client.published} <= set(range(64, 224))


async def test_set_current_limit(fake_client):
    hub, client = await make_hub(fake_client)
    await hub.poll()
    await hub.set_current_limit(10)
    assert client.writes == [(p.TAG_CURRENT_LIMIT, (1000).to_bytes(2, "big"), 0x64)]
    assert hub.state.current_limit_a == 10
    for amps in (5, 17, 32, 0, -1):
        with pytest.raises(WallboxError) as err:
            await hub.set_current_limit(amps)
        assert err.value.key == "current_out_of_range"
    assert len(client.writes) == 1


async def test_current_limit_needs_known_range(fake_client):
    hub, client = await make_hub(fake_client)
    with pytest.raises(WallboxError):
        await hub.set_current_limit(10)
    assert client.writes == []


async def test_charging_guards(fake_client):
    hub, client = await make_hub(fake_client)
    with pytest.raises(WallboxError):  # state unknown
        await hub.set_charging(True)
    await hub.poll()                    # charging
    with pytest.raises(WallboxError) as err:
        await hub.set_charging(True)
    assert err.value.key == "wrong_state" and client.writes == []
    await hub.set_charging(False)
    assert client.writes == [(p.TAG_CHARGE, b"\x00", 0x64)] and hub.state.status == "paused"
    await hub.set_charging(True)
    assert hub.state.status == "charging"
    client.tags[p.TAG_STATE] = b"\x00"  # unplugged
    await hub.poll()
    for on in (True, False):
        with pytest.raises(WallboxError):
            await hub.set_charging(on)


async def test_rejected_and_unanswered_commands(fake_client):
    hub, client = await make_hub(fake_client)
    await hub.poll()
    client.set_result = b"\x01"
    with pytest.raises(WallboxError) as err:
        await hub.set_current_limit(8)
    assert err.value.key == "rejected" and hub.state.current_limit_a == 6
    client.answer = False
    with pytest.raises(WallboxError) as err:
        await hub._request(p.CMD_READ, b"\x2a", timeout=0.05)
    assert err.value.key == "no_reply" and hub._pending == {}


async def test_reply_with_wrong_command_or_topic_is_ignored(fake_client):
    hub, client = await make_hub(fake_client, answer=False)
    task = asyncio.create_task(hub._request(p.CMD_SET, bytes.fromhex("c20a0258"), user_index=1, timeout=0.2))
    await asyncio.sleep(0)
    sequence = client.published[0][1][3]
    client.deliver(box_frame(p.CMD_READ_REPLY, b"\x00", sequence))          # wrong reply type
    client.deliver(box_frame(p.CMD_SET_ACK, b"\x00", sequence), "receive")  # our own direction
    client.deliver(client.published[0][1])                                   # echo of the request
    with pytest.raises(WallboxError):
        await task


async def test_notification_updates_state(fake_client):
    hub, client = await make_hub(fake_client)
    calls = []
    remove = hub.add_listener(lambda: calls.append(1))
    client.deliver(box_frame(p.CMD_NOTIFY, tag_bytes({p.TAG_STATE: b"\x05"}), 240))
    await asyncio.sleep(0)
    assert hub.state.status == "paused" and calls
    remove(); remove()


async def test_outdated_keys_are_detected(fake_client):
    hub, client = await make_hub(fake_client)
    other = {k: (bytes([k + 50]) * 16, iv) for k, (_, iv) in KEYS.items()}
    for _ in range(10):
        client.deliver(box_frame(p.CMD_NOTIFY, tag_bytes({p.TAG_STATE: b"\x05"}), 240, keys=other))
    client.deliver(b"\xa5\x13\xa0\x41" + b"\x00" * 17)  # transport ack, not counted
    await asyncio.sleep(0)
    assert hub.keys_invalid and hub.state.work_state is None and not hub.available
    client.deliver(box_frame(p.CMD_NOTIFY, tag_bytes({p.TAG_STATE: b"\x05"}), 241))
    await asyncio.sleep(0)
    assert not hub.keys_invalid


async def test_auth_failure_and_disconnect(fake_client):
    hub, client = await make_hub(fake_client, connect_code=5)
    assert hub.auth_failed and not hub.connected
    with pytest.raises(WallboxError) as err:
        await hub.poll()
    assert err.value.key == "not_connected"
    hub2, client2 = await make_hub(fake_client, answer=False)
    task = asyncio.create_task(hub2.poll())
    await asyncio.sleep(0)
    client2.on_disconnect(client2, None, None, 7)
    with pytest.raises(WallboxError):
        await task
    assert not hub2.connected


async def test_listener_error_does_not_break_updates(fake_client):
    hub, client = await make_hub(fake_client)
    hub.add_listener(lambda: 1 / 0)
    await hub.poll()
    assert hub.state.power_w == 3325


async def test_slow_poll_reads_settings(fake_client):
    hub, client = await make_hub(fake_client)
    await hub.poll_slow()
    state = hub.state
    assert state.charge_mode == "delayed" and state.energy_limit_kwh == 12 and state.delay_minutes == 180
    assert state.schedule == (19, 0, 22, 0) and state.locked is True and state.alarm_count == 0
    assert (state.overvoltage_v, state.undervoltage_v, state.overcurrent_a) == (270, 90, 8)
    assert state.warnings == {p.TAG_CONTACTOR_WARNING: True, p.TAG_GROUND_WARNING: False, p.TAG_PHASE_WARNING: True}
    assert (state.wifi_ssid, state.ip_address) == ("MyNet", "10.0.0.5")
    assert (state.product, state.variant, state.hardware_version, state.firmware_version) == ("500010", "C0200110", "1.0.0", "1.6.2")
    asked = {tag for batch in client.reads for tag in batch}
    assert not asked & {0x2B, p.TAG_EVENT_LOG}  # write-only and skipped tags are never read


async def test_slow_poll_without_metadata_uses_fallback(fake_client):
    hub, client = await make_hub(fake_client, metadata=False)
    hub_request = hub._request

    async def quick(command, payload, user_index=None, timeout=8):
        return await hub_request(command, payload, user_index, 0.05)
    hub._request = quick
    await hub.poll_slow()
    assert hub.metadata == {} and hub.state.locked is True


async def test_unreadable_tag_is_dropped(fake_client):
    hub, client = await make_hub(fake_client)
    del client.tags[0xC314]
    await hub.poll_slow()
    assert 0xC314 in hub._unreadable and hub.state.charge_mode == "delayed"
    await hub.poll_slow()
    assert all(0xC314 not in batch for batch in client.reads[-8:])


async def test_charge_settings(fake_client):
    hub, client = await make_hub(fake_client)
    with pytest.raises(WallboxError) as err:  # window not known yet
        await hub.set_schedule(start=(6, 0))
    assert err.value.key == "value_unknown"
    await hub.poll_slow()
    await hub.set_charge_mode("scheduled")
    await hub.set_energy_limit(15)
    await hub.set_delay(120)
    await hub.set_schedule(start=(19, 30))
    await hub.set_schedule(end=(6, 45))
    await hub.set_warning(p.TAG_GROUND_WARNING, True)
    await hub.set_locked(False)
    assert [(tag, value.hex()) for tag, value, _ in client.writes] == [
        (p.TAG_CHARGE_MODE, "02"), (p.TAG_ENERGY_LIMIT, "000f"), (p.TAG_DELAY, "0078"),
        (p.TAG_SCHEDULE, "00131e1600"), (p.TAG_SCHEDULE, "00131e062d"), (p.TAG_GROUND_WARNING, "01"), (p.TAG_LOCK, "00"),
    ]
    assert all(control == 0x64 for _, _, control in client.writes)
    state = hub.state
    assert state.charge_mode == "scheduled" and state.energy_limit_kwh == 15 and state.delay_minutes == 120
    assert state.schedule == (19, 30, 6, 45) and state.warnings[p.TAG_GROUND_WARNING] and state.locked is False


async def test_charge_settings_reject_bad_values(fake_client):
    hub, client = await make_hub(fake_client)
    await hub.poll_slow()
    bad = [hub.set_charge_mode("turbo"), hub.set_energy_limit(0), hub.set_energy_limit(201), hub.set_energy_limit(1.5),
           hub.set_delay(0), hub.set_delay(1441), hub.set_schedule(start=(24, 0)), hub.set_schedule(end=(5, 60)),
           hub.set_warning(p.TAG_LOCK, True)]
    for call in bad:
        with pytest.raises(WallboxError) as err:
            await call
        assert err.value.key == "invalid_value"
    assert client.writes == []
