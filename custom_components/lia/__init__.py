"""Lia integration for Home Assistant: the home's conversational assistant in Assist.

Lia (the ``lia`` service of the maison repository) holds the conversation with Gemini and
changes Tempo through Tempo's MCP server. This integration only provides the Assist agent and
the choice of the Gemini model; Tempo's own integration keeps its calendar, sensors and
notifications, refreshed after a change made through Lia.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_TOKEN, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import LiaApiClient, LiaAuthError, LiaError
from .const import DOMAIN

PLATFORMS: list[Platform] = [Platform.CONVERSATION]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type LiaConfigEntry = ConfigEntry[LiaApiClient]


def client_for(hass: HomeAssistant, url: str, token: str, verify_ssl: bool) -> LiaApiClient:
    """A client of Lia on Home Assistant's shared session."""
    return LiaApiClient(async_get_clientsession(hass, verify_ssl=verify_ssl), url, token)


async def async_setup_entry(hass: HomeAssistant, entry: LiaConfigEntry) -> bool:
    """Set up Lia from a config entry (the token is checked first)."""
    client = client_for(
        hass,
        entry.data[CONF_URL],
        entry.data[CONF_API_TOKEN],
        entry.data.get(CONF_VERIFY_SSL, True),
    )
    try:
        await client.llm()
    except LiaAuthError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except LiaError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="cannot_connect",
            translation_placeholders={"error": str(err)},
        ) from err
    entry.runtime_data = client
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: LiaConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
