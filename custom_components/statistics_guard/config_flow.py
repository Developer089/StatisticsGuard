"""Config and options flow for Statistics Guard."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import (
    CONF_ENTITIES,
    CONF_MAX_POWER_KW,
    CONF_MODE,
    CONF_SCAN_INTERVAL_HOURS,
    DEFAULT_MAX_POWER_KW,
    DEFAULT_MODE,
    DEFAULT_SCAN_INTERVAL_HOURS,
    DOMAIN,
    MODE_AUTO,
    MODE_MANUAL,
)


def _schema(current: dict[str, Any]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_MODE, default=current.get(CONF_MODE, DEFAULT_MODE)): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[MODE_MANUAL, MODE_AUTO],
                    translation_key="mode",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Required(
                CONF_MAX_POWER_KW, default=current.get(CONF_MAX_POWER_KW, DEFAULT_MAX_POWER_KW)
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=10000, step=1, unit_of_measurement="kW", mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Required(
                CONF_SCAN_INTERVAL_HOURS,
                default=current.get(CONF_SCAN_INTERVAL_HOURS, DEFAULT_SCAN_INTERVAL_HOURS),
            ): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1, max=24, step=1, unit_of_measurement="h", mode=selector.NumberSelectorMode.BOX
                )
            ),
            vol.Optional(CONF_ENTITIES, default=current.get(CONF_ENTITIES, [])): selector.EntitySelector(
                selector.EntitySelectorConfig(domain="sensor", device_class="energy", multiple=True)
            ),
        }
    )


class StatisticsGuardConfigFlow(ConfigFlow, domain=DOMAIN):
    """Single instance; everything is set in one step."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title="Statistics Guard", data=user_input)
        return self.async_show_form(step_id="user", data_schema=_schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return StatisticsGuardOptionsFlow()


class StatisticsGuardOptionsFlow(OptionsFlow):
    """Change the mode, the limit, the interval and the watched sensors."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)
        current = {**self.config_entry.data, **self.config_entry.options}
        return self.async_show_form(step_id="init", data_schema=_schema(current))
