"""Config, reauth and options flows for Lia (URL, token; the Gemini model in the options)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_API_TOKEN, CONF_URL, CONF_VERIFY_SSL
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import LiaConfigEntry, client_for
from .api import (
    LiaApiClient,
    LiaApiError,
    LiaAuthError,
    LiaConnectionError,
    LiaError,
    normalize_url,
)
from .const import CONF_LLM_MODEL, DOMAIN, LOGGER

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_URL): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
        vol.Required(CONF_API_TOKEN): TextSelector(
            TextSelectorConfig(type=TextSelectorType.PASSWORD)
        ),
        vol.Required(CONF_VERIFY_SSL, default=True): bool,
    }
)
REAUTH_SCHEMA = vol.Schema(
    {vol.Required(CONF_API_TOKEN): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))}
)


async def _validate(client: LiaApiClient) -> dict[str, str]:
    """Call /v1/llm (it needs the token) and map failures to form errors."""
    try:
        await client.llm()
    except LiaAuthError:
        return {"base": "invalid_auth"}
    except LiaConnectionError:
        return {"base": "cannot_connect"}
    except LiaError:
        LOGGER.exception("Unexpected answer from Lia")
        return {"base": "unknown"}
    return {}


class LiaConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the Lia config flow."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: LiaConfigEntry) -> LiaOptionsFlow:
        """Return the options flow."""
        return LiaOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for Lia's URL and token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                url = normalize_url(user_input[CONF_URL])
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            else:
                await self.async_set_unique_id(url)
                self._abort_if_unique_id_configured()
                token, verify = user_input[CONF_API_TOKEN], user_input[CONF_VERIFY_SSL]
                errors = await _validate(client_for(self.hass, url, token, verify))
                if not errors:
                    return self.async_create_entry(
                        title="Lia",
                        data={CONF_URL: url, CONF_API_TOKEN: token, CONF_VERIFY_SSL: verify},
                    )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input),
            errors=errors,
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """Start reauthentication after the token was rejected."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for a new token."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            client = client_for(
                self.hass,
                entry.data[CONF_URL],
                user_input[CONF_API_TOKEN],
                entry.data.get(CONF_VERIFY_SSL, True),
            )
            errors = await _validate(client)
            if not errors:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_API_TOKEN: user_input[CONF_API_TOKEN]}
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=REAUTH_SCHEMA,
            errors=errors,
            description_placeholders={"url": entry.data[CONF_URL]},
        )


class LiaOptionsFlow(OptionsFlow):
    """The Gemini model, held by Lia (``GET``/``PUT /v1/llm``), not stored in the entry."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose the model among those of the Vertex AI project."""
        entry = self.config_entry
        # An entry that did not load (Lia unreachable, token refused) has no client yet.
        client: LiaApiClient = getattr(entry, "runtime_data", None) or client_for(
            self.hass,
            entry.data[CONF_URL],
            entry.data[CONF_API_TOKEN],
            entry.data.get(CONF_VERIFY_SSL, True),
        )
        try:
            state = await client.llm()
        except LiaError as err:
            LOGGER.warning("Could not read Lia's model settings: %s", err)
            return self.async_abort(reason="cannot_connect")
        if not state.get("enabled") or not state.get("models"):
            return self.async_abort(reason="llm_disabled")
        errors: dict[str, str] = {}
        if user_input is not None:
            model = user_input.get(CONF_LLM_MODEL)
            if model and model != state.get("model"):
                errors = await _choose(client, model)
            if not errors:
                return self.async_create_entry(data={})
        selector = SelectSelector(
            SelectSelectorConfig(options=list(state["models"]), mode=SelectSelectorMode.DROPDOWN)
        )
        schema = vol.Schema({vol.Optional(CONF_LLM_MODEL): selector})
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or {CONF_LLM_MODEL: state.get("model")}
            ),
            errors=errors,
        )


async def _choose(client: LiaApiClient, model: str) -> dict[str, str]:
    """Send the chosen model to Lia, which probes it first."""
    try:
        await client.set_llm_model(model)
    except LiaAuthError:
        return {"base": "invalid_auth"}
    except LiaApiError as err:
        LOGGER.warning("Model %s refused by Lia: %s", model, err)
        return {CONF_LLM_MODEL: "model_unavailable"}
    except LiaError:
        return {"base": "cannot_connect"}
    return {}
