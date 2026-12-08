"""Lia's card: served by the integration and loaded on every dashboard page."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

import custom_components.lia as lia
from custom_components.lia.const import CARD_URL, DOMAIN

from .conftest import BASE, calls

CARD_FILE = Path(lia.__file__).parent / "frontend" / "lia-card.js"


def test_the_card_ships_with_the_integration() -> None:
    assert CARD_FILE.is_file()


async def test_the_card_is_served_and_loaded_by_the_frontend(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, DOMAIN, {})

    (paths,) = hass.http.async_register_static_paths.await_args.args  # type: ignore[union-attr]
    (static,) = paths
    assert (static.url_path, static.path) == (CARD_URL, str(CARD_FILE))
    assert CARD_URL in hass.data[DATA_EXTRA_MODULE_URL].urls


async def test_the_card_reads_the_person_s_conversations(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    listed = [{"id": "lia-a", "title": "non", "updated_at": "2026-12-08T13:00:00+00:00"}]
    aioclient_mock.get(f"{BASE}/v1/conversations", json={"conversations": listed})
    connection = Mock(user=Mock(id="ha-user"))
    lia.ws_conversations(hass, connection, {"id": 1, "type": "lia/conversations"})
    await hass.async_block_till_done()
    connection.send_result.assert_called_once_with(1, {"conversations": listed})
    (call,) = calls(aioclient_mock, "GET", "/v1/conversations")
    assert call[1].query["user_id"] == "ha-user"


async def test_the_card_reads_a_conversation(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    said = [{"role": "user", "content": "non", "display": []}]
    history = {"conversation_id": "lia-a", "messages": said}
    aioclient_mock.get(f"{BASE}/v1/history", json=history)
    connection = Mock(user=Mock(id="ha-user"))
    lia.ws_history(hass, connection, {"id": 1, "type": "lia/history"})
    lia.ws_history(hass, connection, {"id": 2, "type": "lia/history", "conversation_id": "lia-a"})
    await hass.async_block_till_done()
    connection.send_result.assert_any_call(1, history)
    first, second = calls(aioclient_mock, "GET", "/v1/history")
    assert dict(first[1].query) == {"user_id": "ha-user"}  # the person's last one
    assert dict(second[1].query) == {"user_id": "ha-user", "conversation_id": "lia-a"}
