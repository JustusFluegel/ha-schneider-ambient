"""Schneider ambient and mirror lights (W. Schneider+Co "ambient lighting" app)."""

from datetime import datetime, timedelta

import voluptuous as vol

from homeassistant.components.light import DOMAIN as LIGHT_DOMAIN
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ADDRESS, EVENT_HOMEASSISTANT_STOP, Platform
from homeassistant.core import Event, HomeAssistant, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv, service
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.typing import ConfigType

from .const import (
    AFTER_ACTION,
    AFTER_MINUTES,
    ATTR_DURATION,
    ATTR_INTERVAL,
    CONF_CONNECTION,
    CONF_MINUTES,
    CONF_STATUS_CHECK,
    CONF_STATUS_SECONDS,
    DEFAULT_MINUTES,
    DEFAULT_STATUS_SECONDS,
    DOMAIN,
    SERVICE_DETECT_BUTTON,
    STAY_CONNECTED,
)
from .device import BLE_ERRORS, SchneiderLight

PLATFORMS = [Platform.LIGHT, Platform.SELECT]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type SchneiderConfigEntry = ConfigEntry[SchneiderLight]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the action."""
    service.async_register_platform_entity_service(
        hass,
        DOMAIN,
        SERVICE_DETECT_BUTTON,
        entity_domain=LIGHT_DOMAIN,
        func="async_detect_button",
        schema={
            vol.Optional(ATTR_DURATION, default=30): vol.All(
                vol.Coerce(float), vol.Range(min=1, max=600)
            ),
            vol.Optional(ATTR_INTERVAL, default=0.2): vol.All(
                vol.Coerce(float), vol.Range(min=0.05, max=10)
            ),
        },
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: SchneiderConfigEntry) -> bool:
    """Set up a light."""
    idle_seconds = {
        STAY_CONNECTED: None,
        AFTER_MINUTES: 60 * entry.options.get(CONF_MINUTES, DEFAULT_MINUTES),
        AFTER_ACTION: 0,
    }[entry.options.get(CONF_CONNECTION, AFTER_MINUTES)]
    status_check = entry.options.get(CONF_STATUS_CHECK, False)
    light = SchneiderLight(hass, entry.data[CONF_ADDRESS], idle_seconds)
    try:
        await light.async_start(read_state=status_check)
    except BLE_ERRORS as err:
        # Home Assistant retries by itself, and at once when it sees the light again.
        raise ConfigEntryNotReady(f"Could not connect to the light: {err}") from err
    entry.runtime_data = light

    async def disconnect(_: Event) -> None:
        await light.async_stop()

    entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, disconnect)
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if status_check:

        async def check(_: datetime) -> None:
            await light.async_check()

        seconds = entry.options.get(CONF_STATUS_SECONDS, DEFAULT_STATUS_SECONDS)
        entry.async_on_unload(
            async_track_time_interval(hass, check, timedelta(seconds=seconds))
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: SchneiderConfigEntry) -> bool:
    """Unload a light."""
    if unloaded := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        await entry.runtime_data.async_stop()
    return unloaded
