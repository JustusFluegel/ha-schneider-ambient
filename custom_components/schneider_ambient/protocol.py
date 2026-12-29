"""The light's Bluetooth protocol, as worked out from the phone app.

There is one characteristic for each setting. Its UUID is the service UUID with 95C0
replaced by the code. Numbers are 16 bits, high byte first, repeated for each channel.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

# LC10 is certain. LC2-1 and LC3 share a service and may only differ in the name.
SERVICES = {
    "b35d95c0-6a68-437e-abe7-0ebffd8e0661": "LC2-1 / LC3",
    "b74e95c0-d194-41ad-8d4c-c6b4719fb816": "LC10",
}
FACTORY_NAMES = {"WSC ©": "LC2-1", "WSC LC3 ©": "LC3", "WSC LC10 ©": "LC10"}

INFO = "95c1"
COLOR_TEMP = "95c2"
BRIGHTNESS = "95c3"
DATE = "95c4"
TIME = "95c5"
STATE = "95c6"
SETTINGS = "95cb"
COMMAND = "95ce"
NAME = "95cf"

KEEP_ALIVE = b"\xaf\x01"

MIN_PERCENT, MAX_PERCENT = 10, 100
MIN_KELVIN, MAX_KELVIN = 2000, 6500

_ON = 0x01  # byte 0
_AUTO = 0x02  # byte 0
_CUSTOM = 0x01  # byte 3
_PRESSED = 0x55  # byte 1


class Mode(StrEnum):
    """What decides brightness and colour."""

    MANUAL = "manual"
    STANDARD = "standard"  # the light's own daylight curve
    CUSTOM = "custom"  # the curve made in the phone app


@dataclass(frozen=True)
class LightState:
    """State of the light. Brightness and colour are kept while it is off."""

    on: bool
    mode: Mode = Mode.MANUAL
    percent: int = MAX_PERCENT
    kelvin: int = 4000


@dataclass(frozen=True)
class LightInfo:
    """What does not change while connected."""

    model: str
    firmware: str | None
    channels: int
    add_dst: bool


def is_light(name: str | None, service_uuids: list[str]) -> bool:
    """Tell if an advertisement is from a light.

    The service is not in the main advertisement, so passive scanners never see it. The
    name starts with WSC unless it was changed. Connecting shows if it is really a light.
    """
    return (name or "").startswith("WSC") or any(
        service.lower() in SERVICES for service in service_uuids
    )


def uuid(service: str, code: str) -> str:
    """Return the UUID of a characteristic."""
    return service[:4] + code + service[8:]


def round_percent(percent: float) -> int:
    """Return the nearest brightness that the light supports."""
    return min(MAX_PERCENT, max(MIN_PERCENT, round(percent)))


def round_kelvin(kelvin: float) -> int:
    """Return the nearest colour temperature that the light supports."""
    return min(MAX_KELVIN, max(MIN_KELVIN, round(kelvin / 100) * 100))


def levels(value: int, channels: int) -> bytes:
    """Return the same value for all channels."""
    return value.to_bytes(2, "big") * channels


def parse_info(service: str, info: bytes, settings: bytes, name: bytes) -> LightInfo:
    """Return the model and firmware."""
    text = name.decode("utf-8", "replace").strip("\0 ")
    return LightInfo(
        model=FACTORY_NAMES.get(text, SERVICES[service]),
        firmware=f"{info[14]:02x}.{info[15]:02x}" if len(info) > 15 else None,
        channels=(settings[2] >> 3 & 3) + 1 if len(settings) > 2 else 1,
        add_dst=len(info) > 6 and bool(info[6] & 1),
    )


def has_curves(state: bytes) -> bool:
    """Tell if the light can switch between its two curves."""
    return len(state) > 3


def is_pressed(state: bytes) -> bool:
    """Tell if the light reports a press of its button."""
    return len(state) > 1 and state[1] == _PRESSED


def parse_state(
    state: bytes, brightness: bytes, color_temp: bytes, last: LightState | None
) -> LightState:
    """Return the state. Levels that make no sense, as may be when off, are not used."""
    if not state:
        raise ValueError("The light sent an empty state")
    if not state[0] & _AUTO:
        mode = Mode.MANUAL
    elif has_curves(state) and state[3] & _CUSTOM:
        mode = Mode.CUSTOM
    else:
        mode = Mode.STANDARD
    last = last or LightState(on=False)
    percent = round(int.from_bytes(brightness[:2], "big") / 100)
    kelvin = int.from_bytes(color_temp[:2], "big")
    return LightState(
        on=bool(state[0] & _ON),
        mode=mode,
        percent=percent if MIN_PERCENT <= percent <= MAX_PERCENT else last.percent,
        kelvin=kelvin if MIN_KELVIN <= kelvin <= MAX_KELVIN else last.kelvin,
    )


def state_bytes(current: bytes, on: bool, mode: Mode, channels: int) -> bytes:
    """Return what to write to switch the light, keeping everything else as it is."""
    flags = current[0] if current else 0
    flags = flags | _ON if on else flags & ~_ON
    flags = flags & ~_AUTO if mode is Mode.MANUAL else flags | _AUTO
    if len(current) <= 2:
        return bytes([flags, 0])
    # The light would stay dark if no channel was on.
    enabled = current[2] or ((1 << channels) - 1 if on else 0)
    extra = current[3] if len(current) > 3 else 0
    if mode is Mode.CUSTOM:
        extra |= _CUSTOM
    elif mode is Mode.STANDARD:
        extra &= ~_CUSTOM
    return bytes([flags, 0, enabled, extra])


def clock_bytes(now: datetime, add_dst: bool) -> tuple[bytes, bytes]:
    """Return date and time like the app: standard time, unless the light wants DST."""
    if not add_dst:
        now = now.replace(tzinfo=None) - (now.dst() or timedelta())
    return (
        bytes([now.year - 2000, now.month, now.day]),
        bytes([now.hour, now.minute, now.second]),
    )
