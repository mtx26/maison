"""Lia integration for Home Assistant: the home's conversational assistant in Assist.

Lia (the ``lia`` service of the maison repository) holds the conversation with Gemini and uses
the services of the home through their MCP servers. This integration provides the Assist agent
and the choice of the Gemini model; each service keeps its own integration (entities, display)
and listens to the ``lia_reply`` event.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import voluptuous as vol
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.websocket_api import async_register_command
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.decorators import async_response, websocket_command
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_API_TOKEN, CONF_URL, CONF_VERIFY_SSL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import LiaApiClient, LiaAuthError, LiaError
from .const import CARD_URL, DOMAIN

PLATFORMS: list[Platform] = [Platform.CONVERSATION]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type LiaConfigEntry = ConfigEntry[LiaApiClient]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Serve Lia's card: the conversation with Lia and the blocks the services show."""
    card = Path(__file__).parent / "frontend" / "lia-card.js"
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(card), cache_headers=False)]
    )
    add_extra_js_url(hass, CARD_URL)
    async_register_command(hass, ws_conversations)
    async_register_command(hass, ws_history)
    return True


def _client(hass: HomeAssistant) -> LiaApiClient:
    entry: LiaConfigEntry = hass.config_entries.async_loaded_entries(DOMAIN)[0]
    return entry.runtime_data


@websocket_command({vol.Required("type"): "lia/conversations"})
@async_response
async def ws_conversations(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """The connected person's conversations with Lia, the last one used first (the card's
    list)."""
    conversations = await _client(hass).conversations(connection.user.id)
    connection.send_result(msg["id"], {"conversations": conversations})


@websocket_command(
    {vol.Required("type"): "lia/history", vol.Optional("conversation_id"): cv.string}
)
@async_response
async def ws_history(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Every message of one of the connected person's conversations (their last one without
    ``conversation_id``): what the card shows when it opens it (Assist's dialog shows none)."""
    history = await _client(hass).history(connection.user.id, msg.get("conversation_id"))
    connection.send_result(msg["id"], history)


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
