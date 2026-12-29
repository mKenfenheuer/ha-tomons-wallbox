"""MQTT link to one wallbox: requests, replies and pushed notifications."""
from __future__ import annotations

import asyncio
import logging
import secrets
import ssl
import time
from collections.abc import Callable

import paho.mqtt.client as mqtt

from . import protocol as p
from .const import MAX_DELAY_MINUTES, MAX_ENERGY_LIMIT_KWH, MAX_CURRENT_A, MAX_UNDECODABLE, MIN_CURRENT_A, STALE_SECONDS

_LOGGER = logging.getLogger(__name__)

POLL_TAGS = (p.TAG_STATE, p.TAG_MEASUREMENT, p.TAG_CURRENT_LIMIT, p.TAG_TEMPERATURE, p.TAG_CURRENT_RANGE)
# Read on the slow cycle when the wallbox does not report its supported tags.
FALLBACK_SLOW_TAGS = (p.TAG_ENERGY_HOURS, p.TAG_ENERGY_DAYS, p.TAG_ENERGY_MONTHS, p.TAG_ALARMS, p.TAG_LOCK)
# Never polled: event log (long, paged) and tags that do not answer a plain read.
SKIP_TAGS = frozenset({p.TAG_EVENT_LOG, 0x15, 0x16, 0xC20D, 0xC21E, 0xC10D})
BATCH_SIZE = 6
SEQ_MIN, SEQ_MAX = 64, 223  # sequence range the wallbox accepts over MQTT
USER_INDEX = 1              # the app sends write commands as user 1
REPLY_FOR = {p.CMD_READ: p.CMD_READ_REPLY, p.CMD_SET: p.CMD_SET_ACK, p.CMD_METADATA: p.CMD_METADATA_REPLY}
AUTH_REFUSED = (4, 5, 134, 135)  # MQTT 3.1.1 and 5 reason codes for bad credentials


class WallboxError(Exception):
    """A request failed. `key` names the translated message."""

    def __init__(self, key: str, placeholders: dict[str, str] | None = None) -> None:
        super().__init__(key)
        self.key = key
        self.placeholders = placeholders or {}


class Hub:
    def __init__(self, loop: asyncio.AbstractEventLoop, broker: str, port: int, user: str, password: str,
                 auth_id: str, keys: p.KeyTable, tls_context: ssl.SSLContext | None = None) -> None:
        p.validate_keys(keys)
        network = [k for k in keys if k >= 16]
        if not network:
            raise p.ProtocolError("no network key")
        self._loop = loop
        self._broker, self._port = broker, port
        self._keys = keys
        self._send_key = min(network)
        self._topic_rx = f"device/{auth_id}/send"       # wallbox -> us
        self._topic_tx = f"device/{auth_id}/receive"    # us -> wallbox
        self._seq = SEQ_MIN + secrets.randbelow(256) % (SEQ_MAX - SEQ_MIN + 1)
        self._pending: dict[int, tuple[int, asyncio.Future]] = {}
        self._lock = asyncio.Lock()
        self._listeners: list[Callable[[], None]] = []
        self._undecodable = 0
        self._stopped = False
        self._lengths: dict[int, int | None] | None = None
        self._unreadable: set[int] = set()
        self.metadata: dict[int, int] = {}
        self.state = p.State()
        self.connected = False
        self.auth_failed = False
        self.keys_invalid = False
        self.last_seen: float | None = None
        client_id = f"ha_{auth_id[:8]}_{secrets.token_hex(3)}"
        try:
            self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
        except AttributeError:  # paho-mqtt 1.x
            self._client = mqtt.Client(client_id=client_id)
        self._client.username_pw_set(user, password)
        if tls_context is not None:  # verified TLS; the vendor broker itself only offers plain MQTT
            self._client.tls_set_context(tls_context)
        self._client.reconnect_delay_set(min_delay=2, max_delay=120)
        self._client.on_connect = self._on_connect
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message

    # --- lifecycle -------------------------------------------------------
    def start(self) -> None:
        """Start the network thread. Does not block on the connection."""
        self._client.connect_async(self._broker, self._port, keepalive=60)
        self._client.loop_start()

    def stop(self) -> None:
        """Blocking; run in an executor."""
        self._stopped = True
        self._client.disconnect()
        self._client.loop_stop()

    def add_listener(self, callback: Callable[[], None]) -> Callable[[], None]:
        self._listeners.append(callback)

        def remove() -> None:
            if callback in self._listeners:
                self._listeners.remove(callback)
        return remove

    @property
    def available(self) -> bool:
        return self.connected and self.last_seen is not None and time.monotonic() - self.last_seen < STALE_SECONDS

    # --- paho callbacks (network thread) ---------------------------------
    def _threadsafe(self, func: Callable, *args) -> None:
        if not self._stopped and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(func, *args)

    def _on_connect(self, client, userdata, flags, reason, properties=None) -> None:
        code = getattr(reason, "value", reason)
        if code == 0:
            client.subscribe(self._topic_rx, qos=1)
        self._threadsafe(self._set_connected, code == 0, code in AUTH_REFUSED)

    def _on_disconnect(self, *args) -> None:
        self._threadsafe(self._set_connected, False, None)

    def _on_message(self, client, userdata, msg) -> None:
        raw = bytes(msg.payload)
        if msg.topic != self._topic_rx or not p.is_application_frame(raw):
            return
        try:
            frame = p.decode(raw, self._keys)
        except Exception:  # never let a malformed frame kill the network thread
            frame = None
        self._threadsafe(self._handle, frame)

    # --- event loop side -------------------------------------------------
    def _set_connected(self, value: bool, auth_failed: bool | None) -> None:
        self.connected = value
        if auth_failed is not None:
            self.auth_failed = auth_failed
        if not value:
            self._fail_pending()
        self._notify()

    def _fail_pending(self) -> None:
        for _, future in self._pending.values():
            if not future.done():
                future.set_exception(WallboxError("not_connected"))
        self._pending.clear()

    def _notify(self) -> None:
        for callback in list(self._listeners):
            try:
                callback()
            except Exception:
                _LOGGER.exception("Listener failed")

    def _handle(self, frame: p.Frame | None) -> None:
        if frame is None:
            # Frames on our topic that no stored key can read: keys are outdated.
            self._undecodable += 1
            if self._undecodable >= MAX_UNDECODABLE and not self.keys_invalid:
                self.keys_invalid = True
                self._notify()
            return
        self._undecodable = 0
        self.keys_invalid = False
        self.last_seen = time.monotonic()
        pending = self._pending.get(frame.sequence)
        if pending is not None and pending[0] == frame.command:
            del self._pending[frame.sequence]
            if not pending[1].done():
                pending[1].set_result(frame)
        if frame.command == p.CMD_NOTIFY:
            tags = p.parse_tags(frame.payload, self._lengths)
        elif frame.command == p.CMD_READ_REPLY and frame.payload[:1] == b"\x00":
            tags = p.parse_tags(frame.payload[1:], self._lengths)
        else:
            return
        if self.state.update(tags):
            self._notify()

    async def _request(self, command: int, payload: bytes, user_index: int | None = None, timeout: float = 8) -> p.Frame:
        async with self._lock:  # one request at a time
            if not self.connected:
                raise WallboxError("not_connected")
            self._seq = SEQ_MIN + (self._seq + 1 - SEQ_MIN) % (SEQ_MAX - SEQ_MIN + 1)
            sequence = self._seq
            future: asyncio.Future = self._loop.create_future()
            self._pending[sequence] = (REPLY_FOR[command], future)
            frame = p.encode(command, payload, sequence, self._keys, self._send_key, user_index)
            try:
                self._client.publish(self._topic_tx, frame, qos=1)
                async with asyncio.timeout(timeout):
                    return await future
            except TimeoutError:
                raise WallboxError("no_reply") from None
            finally:
                self._pending.pop(sequence, None)

    async def poll(self) -> None:
        await self._request(p.CMD_READ, b"".join(p.encode_tag(t) for t in POLL_TAGS))

    async def _load_metadata(self) -> None:
        """Ask once which tags the wallbox supports and how wide their values are."""
        try:
            reply = await self._request(p.CMD_METADATA, b"")
        except WallboxError:
            return
        metadata = p.parse_metadata(reply.payload)
        if metadata:
            self.metadata = metadata
            self._lengths = p.lengths_from_metadata(metadata)
            self._notify()

    def slow_tags(self) -> list[int]:
        if not self.metadata:
            return list(FALLBACK_SLOW_TAGS)
        return [tag for tag, descriptor in self.metadata.items()
                if p.is_readable(descriptor) and tag not in POLL_TAGS and tag not in SKIP_TAGS and tag not in self._unreadable]

    async def _read(self, tags: list[int]) -> bool:
        reply = await self._request(p.CMD_READ, b"".join(p.encode_tag(t) for t in tags))
        return reply.payload[:1] == b"\x00"

    async def poll_slow(self) -> None:
        """Read everything that changes rarely: statistics, settings, device info."""
        if not self.metadata:
            await self._load_metadata()
        lengths = self._lengths or {}
        tags = self.slow_tags()
        single = [t for t in tags if lengths.get(t) is None]  # arrays and strings can be long
        fixed = [t for t in tags if lengths.get(t) is not None]
        batches = [[t] for t in single] + [fixed[i:i + BATCH_SIZE] for i in range(0, len(fixed), BATCH_SIZE)]
        for batch in batches:
            try:
                if await self._read(batch) or len(batch) == 1:
                    continue
                for tag in batch:  # find the tag that makes the batch fail
                    if not await self._read([tag]):
                        self._unreadable.add(tag)
            except WallboxError as err:
                if err.key == "not_connected":
                    return
                if len(batch) == 1:
                    self._unreadable.add(batch[0])

    async def _set(self, tag: int, value: bytes) -> None:
        reply = await self._request(p.CMD_SET, p.encode_tag(tag) + value, user_index=USER_INDEX)
        if reply.payload[:1] != b"\x00":
            raise WallboxError("rejected", {"code": reply.payload[:1].hex() or "-"})
        try:
            if tag in POLL_TAGS or tag == p.TAG_CHARGE:
                await self.poll()
            else:
                await self._read([tag])
        except WallboxError:
            _LOGGER.debug("Command confirmed, follow-up read failed")

    async def set_current_limit(self, amps: float) -> None:
        low = max(MIN_CURRENT_A, self.state.min_current_a or MIN_CURRENT_A)
        high = min(MAX_CURRENT_A, self.state.max_current_a or MIN_CURRENT_A)
        if self.state.max_current_a is None or not low <= amps <= high:
            raise WallboxError("current_out_of_range", {"min": f"{low:g}", "max": f"{high:g}"})
        await self._set(p.TAG_CURRENT_LIMIT, round(amps * 100).to_bytes(2, "big"))

    async def set_charging(self, on: bool) -> None:
        state = self.state.work_state
        allowed = (p.STATE_PLUGGED, p.STATE_WAITING, p.STATE_PAUSED) if on else (p.STATE_WAITING, p.STATE_CHARGING)
        if state not in allowed:
            raise WallboxError("wrong_state", {"state": self.state.status or "unknown"})
        await self._set(p.TAG_CHARGE, b"\x01" if on else b"\x00")

    async def set_locked(self, locked: bool) -> None:
        await self._set(p.TAG_LOCK, b"\x01" if locked else b"\x00")

    async def set_charge_mode(self, mode: str) -> None:
        if mode not in p.CHARGE_MODES:
            raise WallboxError("invalid_value")
        await self._set(p.TAG_CHARGE_MODE, bytes([p.CHARGE_MODES.index(mode) + 1]))

    async def set_energy_limit(self, kwh: float) -> None:
        if kwh != int(kwh) or not 1 <= kwh <= MAX_ENERGY_LIMIT_KWH:
            raise WallboxError("invalid_value")
        await self._set(p.TAG_ENERGY_LIMIT, int(kwh).to_bytes(2, "big"))

    async def set_delay(self, minutes: float) -> None:
        if minutes != int(minutes) or not 1 <= minutes <= MAX_DELAY_MINUTES:
            raise WallboxError("invalid_value")
        await self._set(p.TAG_DELAY, int(minutes).to_bytes(2, "big"))

    async def set_schedule(self, start: tuple[int, int] | None = None, end: tuple[int, int] | None = None) -> None:
        """Change the start or end of the charging window; the other side is kept."""
        current = self.state.schedule
        if current is None:
            raise WallboxError("value_unknown")
        hours = (*(start or current[0:2]), *(end or current[2:4]))
        if not (0 <= hours[0] < 24 and 0 <= hours[1] < 60 and 0 <= hours[2] < 24 and 0 <= hours[3] < 60):
            raise WallboxError("invalid_value")
        await self._set(p.TAG_SCHEDULE, bytes([5, self.state.schedule_flag, *hours]))

    async def set_warning(self, tag: int, on: bool) -> None:
        if tag not in p.WARNING_TAGS:
            raise WallboxError("invalid_value")
        await self._set(tag, b"\x01" if on else b"\x00")
