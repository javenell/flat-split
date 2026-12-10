"""Config and options flow for Flat Split."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import CONF_AI_ENTITY, CONF_CURRENCY, CONF_DATE_FORMAT, DOMAIN, PANEL_TITLE

DATE_FORMAT_SELECTOR = selector.SelectSelector(
    selector.SelectSelectorConfig(
        options=["auto", "DMY", "MDY"],
        translation_key="date_format",
        mode=selector.SelectSelectorMode.DROPDOWN,
    )
)


def _schema(currency: str) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_CURRENCY, default=currency): selector.TextSelector(),
            vol.Required(CONF_DATE_FORMAT, default="auto"): DATE_FORMAT_SELECTOR,
            vol.Optional(CONF_AI_ENTITY): selector.EntitySelector(selector.EntitySelectorConfig(domain="ai_task")),
        }
    )


class FlatSplitConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title=PANEL_TITLE, data={}, options=user_input)
        return self.async_show_form(step_id="user", data_schema=_schema(self.hass.config.currency))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return FlatSplitOptionsFlow()


class FlatSplitOptionsFlow(OptionsFlow):
    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=user_input)
        schema = self.add_suggested_values_to_schema(
            _schema(self.config_entry.options.get(CONF_CURRENCY, self.hass.config.currency)),
            self.config_entry.options,
        )
        return self.async_show_form(step_id="init", data_schema=schema)
