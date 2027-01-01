"""Setup screens."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlowWithReload
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import TextSelector, TextSelectorConfig, TextSelectorType

from . import queries
from .api import EdfAuthError, EdfClient, EdfError
from .bright import BrightAuthError, BrightClient, BrightError
from .const import CONF_ACCOUNT, CONF_BRIGHT_EMAIL, CONF_BRIGHT_PASSWORD, DOMAIN

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


async def _check(hass: HomeAssistant, data: Mapping[str, Any]) -> dict[str, str]:
    client = EdfClient(async_get_clientsession(hass), data[CONF_EMAIL], data[CONF_PASSWORD])
    try:
        result = await client.query(queries.DISCOVER, {"account": data[CONF_ACCOUNT]})
    except EdfAuthError:
        return {"base": "invalid_auth"}
    except EdfError:
        return {"base": "cannot_connect"}
    return {} if result.data.get("account") else {CONF_ACCOUNT: "account_not_found"}


class EdfEnergyUkFlow(ConfigFlow, domain=DOMAIN):
    """Ask for the EDF login and check it."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> BrightOptions:
        """The Configure button."""
        return BrightOptions()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the EDF login."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_input[CONF_ACCOUNT] = user_input[CONF_ACCOUNT].strip().upper()
            await self.async_set_unique_id(user_input[CONF_ACCOUNT])
            self._abort_if_unique_id_configured()
            errors = await _check(self.hass, user_input)
            if not errors:
                return self.async_create_entry(title="EDF Energy UK (Kraken)", data=user_input)
        suggested = {k: v for k, v in (user_input or {}).items() if k != CONF_PASSWORD}
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_EMAIL): str,
                        vol.Required(CONF_PASSWORD): PASSWORD,
                        vol.Required(CONF_ACCOUNT): str,
                    }
                ),
                suggested,
            ),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """EDF refused the saved login."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = await _check(self.hass, {**entry.data, **user_input})
            if not errors:
                return self.async_update_reload_and_abort(entry, data_updates=user_input)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=entry.data[CONF_EMAIL]): str,
                    vol.Required(CONF_PASSWORD): PASSWORD,
                }
            ),
            errors=errors,
        )


class BrightOptions(OptionsFlowWithReload):
    """Add, change or remove the optional Bright login."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the Bright login. A blank email removes it."""
        errors: dict[str, str] = {}
        saved = self.config_entry.options
        if user_input is not None:
            email = (user_input.get(CONF_BRIGHT_EMAIL) or "").strip()
            if not email:
                return self.async_create_entry(data={})
            password = user_input.get(CONF_BRIGHT_PASSWORD) or (
                saved.get(CONF_BRIGHT_PASSWORD) if email == saved.get(CONF_BRIGHT_EMAIL) else None
            )
            if not password:
                errors[CONF_BRIGHT_PASSWORD] = "bright_password_needed"
            else:
                try:
                    found = await BrightClient(async_get_clientsession(self.hass), email, password).meters()
                except BrightAuthError:
                    errors["base"] = "bright_auth"
                except BrightError:
                    errors["base"] = "bright_connect"
                else:
                    if any(found.values()):
                        return self.async_create_entry(
                            data={CONF_BRIGHT_EMAIL: email, CONF_BRIGHT_PASSWORD: password}
                        )
                    errors["base"] = "bright_no_meters"
        email = (user_input or saved).get(CONF_BRIGHT_EMAIL)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Optional(CONF_BRIGHT_EMAIL): str, vol.Optional(CONF_BRIGHT_PASSWORD): PASSWORD}),
                {CONF_BRIGHT_EMAIL: email} if email else {},
            ),
            errors=errors,
        )
