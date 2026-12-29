"""What the light and the mode have in common."""

from homeassistant.components import bluetooth
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity import Entity

from .device import BLE_ERRORS, SchneiderLight
from .protocol import LightState


class SchneiderEntity(Entity):
    """Follows the state and whether the light can be reached.

    The state is what Home Assistant last sent. With the status check it is also read from
    the light.
    """

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, light: SchneiderLight, name: str) -> None:
        """Initialize."""
        self._light = light
        info = light.info
        self._attr_device_info = DeviceInfo(
            connections={(CONNECTION_BLUETOOTH, light.address)},
            name=name,
            manufacturer="W. Schneider+Co",
            model=info.model if info else None,
            sw_version=info.firmware if info else None,
        )

    @property
    def available(self) -> bool:
        """Return if the light can be reached."""
        return self._light.available

    async def async_added_to_hass(self) -> None:
        """Follow the light."""
        self.async_on_remove(self._light.async_add_listener(self.async_write_ha_state))
        self.async_on_remove(
            bluetooth.async_register_callback(
                self.hass,
                self._on_seen,
                {"address": self._light.address, "connectable": True},
                bluetooth.BluetoothScanningMode.PASSIVE,
            )
        )
        self.async_on_remove(
            bluetooth.async_track_unavailable(
                self.hass, self._on_lost, self._light.address, connectable=True
            )
        )

    async def _async_apply(self, state: LightState) -> None:
        try:
            await self._light.async_apply(state)
        except BLE_ERRORS as err:
            raise HomeAssistantError(f"Could not control the light: {err}") from err

    @callback
    def _on_seen(
        self,
        _info: bluetooth.BluetoothServiceInfoBleak,
        _change: bluetooth.BluetoothChange,
    ) -> None:
        self.async_write_ha_state()

    @callback
    def _on_lost(self, _info: bluetooth.BluetoothServiceInfoBleak) -> None:
        self.async_write_ha_state()
