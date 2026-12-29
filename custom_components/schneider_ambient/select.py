"""Mode entity: manual or automatic daylight."""

from dataclasses import replace

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import SchneiderConfigEntry
from .device import SchneiderLight
from .entity import SchneiderEntity
from .protocol import LightState, Mode


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SchneiderConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the mode."""
    async_add_entities([SchneiderMode(entry.runtime_data, entry.title)])


class SchneiderMode(SchneiderEntity, SelectEntity):
    """What decides brightness and colour."""

    _attr_translation_key = "mode"

    def __init__(self, light: SchneiderLight, name: str) -> None:
        """Initialize."""
        super().__init__(light, name)
        self._attr_unique_id = f"{light.address}_mode"
        self._attr_options = [
            mode for mode in Mode if light.has_curves or mode is not Mode.CUSTOM
        ]

    @property
    def current_option(self) -> str | None:
        """Return the mode, or None before the first command."""
        return self._light.state.mode if self._light.state else None

    async def async_select_option(self, option: str) -> None:
        """Change the mode. A light that is off stays off."""
        # If it is not known whether the light is on, turn it on.
        state = self._light.state or LightState(on=True)
        await self._async_apply(replace(state, mode=Mode(option)))
