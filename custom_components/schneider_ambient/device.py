"""Connection to one light."""

import asyncio
from collections.abc import Callable
from datetime import timedelta
import logging
from typing import Any

from bleak import BleakClient
from bleak.backends.characteristic import BleakGATTCharacteristic
from bleak.backends.device import BLEDevice
from bleak.exc import BleakCharacteristicNotFoundError, BleakError
import bleak_retry_connector
from bleak_retry_connector import BleakNotFoundError, establish_connection

from homeassistant.components import bluetooth
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.event import async_call_later, async_track_time_interval
from homeassistant.util import dt as dt_util

from .protocol import (
    BRIGHTNESS,
    COLOR_TEMP,
    COMMAND,
    DATE,
    INFO,
    KEEP_ALIVE,
    NAME,
    SERVICES,
    SETTINGS,
    STATE,
    TIME,
    LightInfo,
    LightState,
    Mode,
    clock_bytes,
    has_curves,
    is_pressed,
    levels,
    parse_info,
    parse_state,
    state_bytes,
    uuid,
)

_LOGGER = logging.getLogger(__name__)

IO_TIMEOUT = 10
RECONNECT_INTERVAL = timedelta(seconds=10)
KEEP_ALIVE_INTERVAL = timedelta(seconds=5)  # like the app
CLOCK_INTERVAL = 6 * 3600
# With quick status checks, only read the levels this often. The state is read each time.
LEVELS_INTERVAL = 2

# Self-test: states to set, and seconds to wait before checking them.
SELF_TEST = (
    (LightState(on=True, percent=30, kelvin=3000), 10),
    (LightState(on=False, percent=30, kelvin=3000), 2),
    (LightState(on=True, percent=70, kelvin=5000), 2),
)
SELF_TEST_PERCENT = 1
SELF_TEST_KELVIN = 100

MAX_CHANGES = 200

BLE_ERRORS = (BleakError, TimeoutError, OSError, EOFError)


class SchneiderLight:
    """Connects when needed.

    idle_seconds is how long to stay connected after a command: 0 disconnects at once,
    None never disconnects and also reconnects after a lost connection.

    Home Assistant picks the local adapter or proxy for every new connection.
    """

    def __init__(
        self, hass: HomeAssistant, address: str, idle_seconds: float | None = 0
    ) -> None:
        """Initialize; this does not connect yet."""
        self.address = address
        self.state: LightState | None = None  # last sent or read; None: not known
        self.info: LightInfo | None = None
        self.has_curves = False
        self._hass = hass
        self._idle_seconds = idle_seconds
        self._client: BleakClient | None = None
        self._service = ""
        self._lock = asyncio.Lock()
        self._watching = False  # a button detection is running and needs the connection
        self._stopped = False
        self._clock_set: float | None = None
        self._levels: tuple[float, bytes, bytes] | None = None
        self._last_flags: bytes | None = None
        self._cancel_idle: CALLBACK_TYPE | None = None
        self._cancel_keep_alive: CALLBACK_TYPE | None = None
        self._cancel_reconnect: CALLBACK_TYPE | None = None
        self._listeners: list[Callable[[], None]] = []

    @property
    def connected(self) -> bool:
        """Return if there is an open connection."""
        return self._client is not None and self._client.is_connected

    @property
    def available(self) -> bool:
        """Return if the light can be reached. It may not advertise while connected."""
        return self.connected or bluetooth.async_address_present(
            self._hass, self.address, connectable=True
        )

    @callback
    def async_add_listener(self, listener: Callable[[], None]) -> CALLBACK_TYPE:
        """Call listener when the state changes or the connection is lost."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_set_state(self, state: LightState) -> None:
        """Remember a state and tell the entities if it is new."""
        if state != self.state:
            self.state = state
            self._notify_listeners()

    @callback
    def _notify_listeners(self) -> None:
        for listener in list(self._listeners):
            listener()

    async def async_start(self, read_state: bool) -> None:
        """Check that the light can be reached, and stay connected if set to."""
        async with self._lock:
            try:
                await self._ensure_connected()
                if read_state:
                    self.async_set_state(await self._read_state())
            except BaseException:
                await self._disconnect()
                raise
            if self._idle_seconds is not None:
                await self._disconnect()
                return
        self._cancel_reconnect = async_track_time_interval(
            self._hass, self._async_reconnect, RECONNECT_INTERVAL
        )

    async def async_stop(self) -> None:
        """Disconnect for good."""
        self._stopped = True
        if self._cancel_reconnect is not None:
            self._cancel_reconnect()
            self._cancel_reconnect = None
        async with self._lock:
            self._stop_idle_timer()
            await self._disconnect()

    async def async_check(self) -> None:
        """Read the state from the light."""
        if self._lock.locked() or not self.available:
            return  # busy: the next check will do
        async with self._lock:
            was_connected = self.connected
            try:
                await self._ensure_connected()
                state = await self._read_state()
            except BLE_ERRORS as err:
                _LOGGER.debug("%s: status check failed: %r", self.address, err)
                await self._disconnect()
                self._notify_listeners()
                return
            finally:
                # If the connection was in use, leave the idle timer alone.
                if (
                    not was_connected
                    and self._idle_seconds is not None
                    and not self._watching
                ):
                    await self._disconnect()
            self.async_set_state(state)

    async def async_apply(self, state: LightState) -> None:
        """Set the state. Levels are only sent if the light is on and in manual mode."""
        async with self._lock:
            self._stop_idle_timer()
            was_connected = self.connected
            try:
                try:
                    await self._write_state(state)
                except BLE_ERRORS as err:
                    await self._disconnect()
                    if not was_connected:
                        raise
                    # The open connection turned out to be dead, so use a new one.
                    _LOGGER.debug(
                        "%s: write failed, reconnecting: %r", self.address, err
                    )
                    await self._write_state(state)
            finally:
                await self._release()
            self.async_set_state(state)

    async def async_self_test(self) -> bool:
        """Test if the light reports its real state. This changes the light.

        Afterwards the light is as it was before: as it reported if it passed the test, and
        otherwise at the last known state, or off.
        """
        async with self._lock:
            self._stop_idle_timer()
            try:
                await self._ensure_connected()
                before = await self._read_state()
                passed = await self._reports_real_state()
                if not passed:
                    before = self.state or LightState(on=False)
                # The light keeps its manual levels while off, so put them back first.
                await self._ensure_connected()
                await self._write_levels(before)
                await self._write_state(before)
                self.async_set_state(before)
                return passed
            finally:
                await self._release()

    async def _reports_real_state(self) -> bool:
        for sent, seconds in SELF_TEST:
            await self._write_state(sent)
            await asyncio.sleep(seconds)
            # The state can be right on the same connection but wrong on a new one.
            for connection in ("same", "new"):
                if connection == "new":
                    await self._disconnect()
                await self._ensure_connected()
                read = await self._read_state()
                passed = (read.on, read.mode) == (sent.on, sent.mode) and (
                    not sent.on
                    or (
                        abs(read.percent - sent.percent) <= SELF_TEST_PERCENT
                        and abs(read.kelvin - sent.kelvin) <= SELF_TEST_KELVIN
                    )
                )
                _LOGGER.log(
                    logging.INFO if passed else logging.WARNING,
                    "%s: self-test %s: sent %s, read %s on the %s connection",
                    self.address,
                    "ok" if passed else "failed",
                    sent,
                    read,
                    connection,
                )
                if not passed:
                    return False
        return True

    @property
    def watching(self) -> bool:
        """Return if a button detection is running."""
        return self._watching

    async def async_watch(
        self,
        duration: float,
        interval: float,
        on_change: Callable[[dict[str, Any]], None],
    ) -> dict[str, Any]:
        """Report everything that changes, to find out what a button press does.

        This only reads. It reads the on/off state every interval, and in turn one of the
        other values. It also listens to all notifications that the light offers.
        """
        loop = asyncio.get_running_loop()
        start = loop.time()
        values: dict[str, bytes] = {}
        changes: list[dict[str, Any]] = []
        reads = errors = 0
        read_time = 0.0
        pressed = False
        notifying: list[str] = []
        subscribed: BleakClient | None = None

        @callback
        def record(code: str, data: bytes, source: str) -> None:
            nonlocal pressed
            changed = values.get(code) != data
            known = code in values
            if source == "read":
                values[code] = data
                if not changed or not known:
                    return  # the first value may be left from an earlier press
            if code == STATE:
                pressed |= is_pressed(data)
            if len(changes) >= MAX_CHANGES:
                return
            change: dict[str, Any] = {
                "seconds": round(loop.time() - start, 2),
                "time": dt_util.now().isoformat(timespec="milliseconds"),
                "characteristic": code.upper(),
                "source": source,
                "raw": data.hex(" "),
            }
            if code == STATE:
                change["button_pressed"] = is_pressed(data)
                change["on"] = bool(data and data[0] & 1)
            changes.append(change)
            _LOGGER.info("%s: %s", self.address, change)
            on_change(change)

        async def subscribe() -> None:
            nonlocal subscribed
            assert self._client is not None
            subscribed = self._client
            notifying.clear()
            service = self._client.services.get_service(self._service)
            assert service is not None
            for char in service.characteristics:
                if not {"notify", "indicate"} & set(char.properties):
                    continue
                code = char.uuid[4:8].lower()

                @callback
                def received(
                    _: BleakGATTCharacteristic, data: bytearray, code: str = code
                ) -> None:
                    record(code, bytes(data), "notification")

                async with asyncio.timeout(IO_TIMEOUT):
                    await self._client.start_notify(char, received)
                notifying.append(code)

        self._watching = True
        try:
            cycle = 0
            first: dict[str, str] = {}
            while not self._stopped and (
                (began := loop.time()) - start < duration or not cycle
            ):
                others = (BRIGHTNESS, COLOR_TEMP, INFO)
                # All of them at first, so that there is something to compare with.
                codes = (STATE, *(others if not first else [others[cycle % 3]]))
                try:
                    async with self._lock:
                        await self._ensure_connected()
                        if subscribed is not self._client:
                            await subscribe()
                        for code in codes:
                            read_began = loop.time()
                            data = await self._read(code)
                            read_time += loop.time() - read_began
                            reads += 1
                            record(code, data, "read")
                    if not first:
                        first = {code.upper(): values[code].hex(" ") for code in codes}
                except BLE_ERRORS as err:
                    if not first:
                        raise
                    _LOGGER.debug("%s: watching: %r", self.address, err)
                    errors += 1
                    async with self._lock:
                        await self._disconnect()
                cycle += 1
                left = duration - (loop.time() - start)
                await asyncio.sleep(max(0, min(left, interval - (loop.time() - began))))
        finally:
            async with self._lock:
                self._watching = False
                if subscribed is not None and subscribed is self._client:
                    await self._stop_notify(notifying)
                await self._release()
        return {
            "button_pressed": pressed,
            "changes": changes,
            "first_values": first,
            "notifications_from": [code.upper() for code in notifying],
            "polls": cycle,
            "polls_per_second": round(cycle / max(loop.time() - start, 0.001), 1),
            "average_read_ms": round(1000 * read_time / max(reads, 1)),
            "errors": errors,
        }

    async def _stop_notify(self, codes: list[str]) -> None:
        for code in codes:
            try:
                async with asyncio.timeout(IO_TIMEOUT):
                    assert self._client is not None
                    await self._client.stop_notify(uuid(self._service, code))
            except BLE_ERRORS as err:
                _LOGGER.debug("%s: stop_notify failed: %r", self.address, err)
                await self._disconnect()
                return

    async def _release(self) -> None:
        """Disconnect now, later or never, as set."""
        if self._watching:
            return
        if self._idle_seconds == 0:
            await self._disconnect()
        elif self._idle_seconds is not None and self.connected:
            self._start_idle_timer(self._idle_seconds)

    async def _async_reconnect(self, _now: object) -> None:
        if self.connected or self._lock.locked() or not self.available:
            return
        async with self._lock:
            try:
                await self._ensure_connected()
            except BLE_ERRORS as err:
                _LOGGER.debug("%s: reconnecting failed: %r", self.address, err)
                return
        self._notify_listeners()

    async def _read_state(self) -> LightState:
        """Read on/off and mode, and also the levels unless that was just done."""
        now = asyncio.get_running_loop().time()
        raw = await self._read(STATE)
        if (
            self._levels is None
            or raw != self._last_flags
            or now - self._levels[0] >= LEVELS_INTERVAL
        ):
            self._levels = (
                now,
                await self._read(BRIGHTNESS),
                await self._read(COLOR_TEMP),
            )
        self._last_flags = raw
        try:
            return parse_state(raw, *self._levels[1:], self.state)
        except ValueError as err:
            raise BleakError(str(err)) from err

    async def _write_state(self, state: LightState) -> None:
        await self._ensure_connected()
        assert self.info is not None
        self._levels = None
        current = await self._read(STATE)
        await self._write(
            STATE, state_bytes(current, state.on, state.mode, self.info.channels)
        )
        if state.on and state.mode is Mode.MANUAL:
            await self._write_levels(state)

    async def _write_levels(self, state: LightState) -> None:
        assert self.info is not None
        self._levels = None
        channels = self.info.channels
        await self._write(BRIGHTNESS, levels(state.percent * 100, channels))
        await self._write(COLOR_TEMP, levels(state.kelvin, channels))

    async def _read(self, code: str) -> bytes:
        assert self._client is not None
        async with asyncio.timeout(IO_TIMEOUT):
            return bytes(await self._client.read_gatt_char(uuid(self._service, code)))

    async def _read_optional(self, code: str) -> bytes:
        try:
            return await self._read(code)
        except BLE_ERRORS as err:
            if not self.connected:
                raise
            _LOGGER.debug("%s: reading %s failed: %r", self.address, code, err)
            return b""

    async def _write(self, code: str, data: bytes) -> None:
        assert self._client is not None
        # With response: BlueZ drops the connection on an acknowledgement that it did not
        # ask for.
        async with asyncio.timeout(IO_TIMEOUT):
            await self._client.write_gatt_char(
                uuid(self._service, code), data, response=True
            )

    async def _ensure_connected(self) -> None:
        """Connect if needed, and keep the light's clock right."""
        if not self.connected:
            await self._connect()
        now = asyncio.get_running_loop().time()
        if self._clock_set is None or now - self._clock_set >= CLOCK_INTERVAL:
            self._clock_set = now
            await self._set_clock()

    async def _connect(self) -> None:
        if self._stopped:
            raise BleakError("The light was removed or is being reloaded")
        self._stop_keep_alive()
        self._client = None
        self._levels = None
        client = await establish_connection(
            # Looked up here and not imported, because Home Assistant swaps in its own
            # class, the one that knows about proxies, when Bluetooth starts.
            bleak_retry_connector.BleakClientWithServiceCache,
            self._ble_device(),
            self.address,
            disconnected_callback=self._on_disconnected,
            ble_device_callback=self._ble_device,
            max_attempts=3,
        )
        self._client = client
        try:
            for service in SERVICES:
                if client.services.get_service(service) is not None:
                    self._service = service
                    break
            else:
                raise BleakCharacteristicNotFoundError(next(iter(SERVICES)))
            if self.info is None:
                self.has_curves = has_curves(await self._read(STATE))
                self.info = parse_info(
                    self._service,
                    *[await self._read_optional(c) for c in (INFO, SETTINGS, NAME)],
                )
                _LOGGER.debug("%s: %s", self.address, self.info)
        except BaseException:
            await self._disconnect()
            raise
        self._cancel_keep_alive = async_track_time_interval(
            self._hass, self._async_keep_alive, KEEP_ALIVE_INTERVAL
        )

    async def _set_clock(self) -> None:
        """Set date and time, which the daylight curve needs. The app does this too."""
        assert self.info is not None
        date, time = clock_bytes(dt_util.now(), self.info.add_dst)
        try:
            await self._write(DATE, date)
            await self._write(TIME, time)
        except BLE_ERRORS as err:
            if not self.connected:
                self._clock_set = None
                raise
            _LOGGER.debug("%s: setting the clock failed: %r", self.address, err)

    async def _async_keep_alive(self, _now: object) -> None:
        async with self._lock:
            if not self.connected:
                return
            try:
                await self._write(COMMAND, KEEP_ALIVE)
            except BLE_ERRORS as err:
                _LOGGER.debug("%s: keep-alive failed: %r", self.address, err)
                await self._disconnect()
                self._notify_listeners()

    def _ble_device(self) -> BLEDevice:
        device = bluetooth.async_ble_device_from_address(
            self._hass, self.address, connectable=True
        )
        if device is None:
            raise BleakNotFoundError(
                "The light is not in range of a Bluetooth adapter or proxy that can"
                " connect to it"
            )
        return device

    @callback
    def _on_disconnected(self, client: BleakClient) -> None:
        if client is not self._client:  # disconnected by us
            return
        _LOGGER.debug("%s: connection lost", self.address)
        self._clock_set = None  # it may have lost power
        self._stop_keep_alive()
        self._notify_listeners()

    async def _disconnect(self) -> None:
        self._stop_keep_alive()
        client, self._client = self._client, None
        if client is None:
            return
        try:
            await client.disconnect()
        except BLE_ERRORS as err:
            _LOGGER.debug("%s: disconnect failed: %r", self.address, err)

    @callback
    def _stop_keep_alive(self) -> None:
        if self._cancel_keep_alive is not None:
            self._cancel_keep_alive()
            self._cancel_keep_alive = None

    @callback
    def _start_idle_timer(self, seconds: float) -> None:
        self._stop_idle_timer()
        self._cancel_idle = async_call_later(self._hass, seconds, self._async_idle)

    @callback
    def _stop_idle_timer(self) -> None:
        if self._cancel_idle is not None:
            self._cancel_idle()
            self._cancel_idle = None

    async def _async_idle(self, _now: object) -> None:
        self._cancel_idle = None
        async with self._lock:
            # Unless a command or a button detection came in while waiting.
            if self._cancel_idle is None and not self._watching:
                await self._disconnect()
