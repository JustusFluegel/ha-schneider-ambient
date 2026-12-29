"""Light entity."""

from dataclasses import asdict, replace
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_COLOR_TEMP_KELVIN,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant, ServiceResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity

from . import SchneiderConfigEntry
from .const import EVENT_CHANGE
from .device import BLE_ERRORS, SchneiderLight
from .entity import SchneiderEntity
from .protocol import (
    MAX_KELVIN,
    MIN_KELVIN,
    LightState,
    Mode,
    round_kelvin,
    round_percent,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SchneiderConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the light."""
    async_add_entities([SchneiderLightEntity(entry.runtime_data, entry.title)])


class LastState(ExtraStoredData):
    """The last state, kept over a restart."""

    def __init__(self, state: LightState | None) -> None:
        """Initialize."""
        self._state = state

    def as_dict(self) -> dict[str, Any]:
        """Return the data to store."""
        return asdict(self._state) if self._state else {}


class SchneiderLightEntity(SchneiderEntity, LightEntity, RestoreEntity):
    """The light. Percentages are the same as in the phone app."""

    _attr_name = None
    _attr_supported_color_modes = {ColorMode.COLOR_TEMP}
    _attr_color_mode = ColorMode.COLOR_TEMP
    _attr_min_color_temp_kelvin = MIN_KELVIN
    _attr_max_color_temp_kelvin = MAX_KELVIN

    def __init__(self, light: SchneiderLight, name: str) -> None:
        """Initialize."""
        super().__init__(light, name)
        self._attr_unique_id = light.address

    @property
    def is_on(self) -> bool | None:
        """Return if the light is on, or None before the first command."""
        return self._light.state.on if self._light.state else None

    @property
    def brightness(self) -> int | None:
        """Return the brightness, 1-255."""
        if self._light.state is None:
            return None
        return round(self._light.state.percent * 255 / 100)

    @property
    def color_temp_kelvin(self) -> int | None:
        """Return the colour temperature."""
        return self._light.state.kelvin if self._light.state else None

    @property
    def extra_restore_state_data(self) -> LastState:
        """Return what to keep over a restart."""
        return LastState(self._light.state)

    async def async_added_to_hass(self) -> None:
        """Restore the last state, unless the light has told its own."""
        await super().async_added_to_hass()
        if (
            self._light.state is None
            and (last := await self.async_get_last_extra_data()) is not None
            and (data := last.as_dict())
        ):
            self._light.async_set_state(
                LightState(**{**data, "mode": Mode(data["mode"])})
            )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on. Choosing brightness or colour ends the automatic mode."""
        state = replace(self._light.state or LightState(on=True), on=True)
        if ATTR_BRIGHTNESS in kwargs:
            percent = round_percent(kwargs[ATTR_BRIGHTNESS] * 100 / 255)
            state = replace(state, percent=percent, mode=Mode.MANUAL)
        if ATTR_COLOR_TEMP_KELVIN in kwargs:
            kelvin = round_kelvin(kwargs[ATTR_COLOR_TEMP_KELVIN])
            state = replace(state, kelvin=kelvin, mode=Mode.MANUAL)
        await self._async_apply(state)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        state = self._light.state or LightState(on=False)
        await self._async_apply(replace(state, on=False))

    async def async_detect_button(
        self, duration: float, interval: float
    ) -> ServiceResponse:
        """Report what changes when the button on the light is pressed."""
        if self._light.watching:
            raise HomeAssistantError("Button detection is already running")

        @callback
        def on_change(change: dict[str, Any]) -> None:
            self.hass.bus.async_fire(
                EVENT_CHANGE, {"entity_id": self.entity_id, **change}
            )

        try:
            return await self._light.async_watch(duration, interval, on_change)
        except BLE_ERRORS as err:
            raise HomeAssistantError(f"Could not read from the light: {err}") from err
