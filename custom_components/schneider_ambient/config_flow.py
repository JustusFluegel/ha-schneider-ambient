"""Config flow: find a light and test it."""

import asyncio
import logging
from typing import Any

from bleak.exc import BleakCharacteristicNotFoundError
import voluptuous as vol

from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
)
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .const import (
    AFTER_ACTION,
    AFTER_MINUTES,
    CONF_CONNECTION,
    CONF_MINUTES,
    CONF_STATUS_CHECK,
    CONF_STATUS_SECONDS,
    DEFAULT_MINUTES,
    DEFAULT_STATUS_SECONDS,
    DOMAIN,
    MIN_STATUS_SECONDS,
    MIN_STATUS_SECONDS_DISCONNECTED,
    STAY_CONNECTED,
)
from .device import BLE_ERRORS, SchneiderLight
from .protocol import SERVICES

_LOGGER = logging.getLogger(__name__)


def _number(minimum: float, maximum: float, step: float, unit: str) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=step,
            mode=NumberSelectorMode.BOX,
            unit_of_measurement=unit,
        )
    )


OPTIONS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CONNECTION, default=AFTER_MINUTES): SelectSelector(
            SelectSelectorConfig(
                options=[STAY_CONNECTED, AFTER_MINUTES, AFTER_ACTION],
                mode=SelectSelectorMode.LIST,
                translation_key=CONF_CONNECTION,
            )
        ),
        vol.Required(CONF_MINUTES, default=DEFAULT_MINUTES): _number(
            1, 1440, 1, UnitOfTime.MINUTES
        ),
        vol.Required(CONF_STATUS_CHECK, default=False): BooleanSelector(),
        vol.Required(CONF_STATUS_SECONDS, default=DEFAULT_STATUS_SECONDS): _number(
            MIN_STATUS_SECONDS, 86400, 0.1, UnitOfTime.SECONDS
        ),
    }
)


def _title(address: str) -> str:
    return f"Schneider light {address.replace(':', '')[-4:]}"


class SchneiderConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize."""
        self._address = ""
        self._error: str | None = None
        self._test: asyncio.Task[bool] | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowWithReload:
        """Return the options flow."""
        return SchneiderOptionsFlow()

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a light found by Home Assistant."""
        self._address = discovery_info.address
        await self.async_set_unique_id(self._address)
        self._abort_if_unique_id_configured()
        self.context["title_placeholders"] = {"name": _title(self._address)}
        return await self.async_step_confirm()

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask before starting the self-test, or again after it failed."""
        if user_input is not None:
            return await self.async_step_self_test()
        return self.async_show_form(
            step_id="confirm",
            description_placeholders={"name": _title(self._address)},
            errors={"base": self._error} if self._error else None,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Repeat the self-test for a light that is already added."""
        self._address = self._get_reconfigure_entry().data[CONF_ADDRESS]
        return await self.async_step_confirm()

    async def async_step_self_test(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Test if the light reports its real state."""
        if self._test is None:
            light = SchneiderLight(self.hass, self._address)
            if self.source == SOURCE_RECONFIGURE:
                entry = self._get_reconfigure_entry()
                if entry.state is ConfigEntryState.LOADED:
                    light = entry.runtime_data  # it may hold the only connection
            self._test = self.hass.async_create_task(light.async_self_test())
        if not self._test.done():
            return self.async_show_progress(
                step_id="self_test",
                progress_action="self_test",
                progress_task=self._test,
            )
        return self.async_show_progress_done(next_step_id="finish")

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Add the light, with the status check on if it passed the test."""
        assert self._test is not None
        test, self._test = self._test, None
        self._error = None
        try:
            passed = test.result()
        except BleakCharacteristicNotFoundError:
            return self.async_abort(reason="not_supported")
        except BLE_ERRORS as err:
            _LOGGER.warning("Self-test of %s failed: %s", self._address, err)
            self._error = "cannot_connect"
            return await self.async_step_confirm()

        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            return self.async_update_reload_and_abort(
                entry,
                options={**entry.options, CONF_STATUS_CHECK: passed},
                reason="status_check_on" if passed else "status_check_off",
            )
        return self.async_create_entry(
            title=_title(self._address),
            data={CONF_ADDRESS: self._address},
            options={CONF_STATUS_CHECK: passed},
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a light."""
        if user_input is not None:
            self._address = user_input[CONF_ADDRESS]
            await self.async_set_unique_id(self._address, raise_on_progress=False)
            self._abort_if_unique_id_configured()
            return await self.async_step_self_test()

        configured = self._async_current_ids(include_ignore=False)
        lights = {
            info.address: f"{_title(info.address)} ({info.address}, {info.rssi} dBm)"
            for info in async_discovered_service_info(self.hass, connectable=True)
            if info.address not in configured
            and SERVICES.keys() & {uuid.lower() for uuid in info.service_uuids}
        }
        if not lights:
            return self.async_abort(reason="no_devices_found")
        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema({vol.Required(CONF_ADDRESS): vol.In(lights)}),
        )


class SchneiderOptionsFlow(OptionsFlowWithReload):
    """Choose when to disconnect, and whether to check the status."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options."""
        errors = {}
        if user_input is not None:
            if (
                not user_input[CONF_STATUS_CHECK]
                or user_input[CONF_CONNECTION] == STAY_CONNECTED
                or user_input[CONF_STATUS_SECONDS] >= MIN_STATUS_SECONDS_DISCONNECTED
            ):
                return self.async_create_entry(data=user_input)
            errors[CONF_STATUS_SECONDS] = "needs_connection"
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                OPTIONS_SCHEMA, user_input or self.config_entry.options
            ),
            errors=errors,
            description_placeholders={"seconds": str(MIN_STATUS_SECONDS_DISCONNECTED)},
        )
