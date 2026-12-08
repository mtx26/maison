"""Conversation agent tests (Lia mocked)."""

from __future__ import annotations

from typing import Any

import pytest
from aiohttp import ServerDisconnectedError
from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from .conftest import BASE, calls

AGENT = "conversation.lia_assistant"


async def _converse(hass: HomeAssistant, text: str, language: str = "fr") -> intent.IntentResponse:
    result = await conversation.async_converse(
        hass, text, None, Context(), language=language, agent_id=AGENT
    )
    assert result.conversation_id
    return result.response


async def test_agent_registered(hass: HomeAssistant, init_integration: MockConfigEntry) -> None:
    """The agent exists and supports French and English."""
    assert hass.states.get(AGENT) is not None
    agent = conversation.async_get_agent(hass, AGENT)
    assert agent is not None
    assert agent.supported_languages == ["fr", "en"]


async def test_the_reply_is_spoken_and_its_servers_told(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    """Lia's reply is spoken; ``lia_reply`` names the servers of the turn with the reply, for
    their integrations (this agent knows none of them)."""
    events = async_capture_events(hass, "lia_reply")
    answer = {"reply": "Tâche ajoutée.", "changed": True, "servers": ["planner"]}
    aioclient_mock.post(f"{BASE}/v1/conversation", json=answer)
    response = await _converse(hass, "message")
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert response.speech["plain"]["speech"] == "Tâche ajoutée."
    sent = calls(aioclient_mock, "POST", "/v1/conversation")[-1]
    # Assist's dialog (a ULID): no conversation, Lia continues the person's last one.
    assert sent[2] == {"text": "message"}
    assert sent[3]["Idempotency-Key"]
    assert [e.data for e in events] == [{"servers": ["planner"], "reply": answer}]


async def test_the_blocks_come_with_the_reply_for_lia_s_card(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    """The blocks the services show travel in the reply itself (what ``conversation/process``
    sends, ``ConversationResult.as_dict``): Lia's card draws them under their answer."""
    block = {"element": "planner-preview", "title": "Aperçu", "text": "avant/après"}
    answer = {"reply": "D'accord ?", "servers": ["planner"], "display": [block]}
    aioclient_mock.post(f"{BASE}/v1/conversation", json=answer)
    result = await conversation.async_converse(
        hass, "message", None, Context(), language="fr", agent_id=AGENT
    )
    speech = result.as_dict()["response"]["speech"]["plain"]
    assert speech == {"speech": "D'accord ?", "extra_data": {"display": [block]}}


async def test_a_reply_without_server_fires_nothing(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    """Gemini unavailable: no server took part, no event."""
    events = async_capture_events(hass, "lia_reply")
    aioclient_mock.post(
        f"{BASE}/v1/conversation", json={"reply": "Indisponible.", "changed": False}
    )
    await _converse(hass, "message")
    assert events == []


async def test_a_dropped_connection_is_retried_once_with_the_same_key(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A connection dropped before the reply is sent again once with the same idempotency key
    (Lia and the server then give back the reply kept with its effects)."""
    session = async_get_clientsession(hass)
    original = session._request
    sent: list[dict[str, Any]] = []

    async def disconnect_once(*args: Any, **kwargs: Any) -> Any:
        sent.append(kwargs)
        if len(sent) == 1:
            raise ServerDisconnectedError()
        return await original(*args, **kwargs)

    monkeypatch.setattr(session, "_request", disconnect_once)
    aioclient_mock.post(f"{BASE}/v1/conversation", json={"reply": "Confirmé", "changed": False})
    response = await _converse(hass, "oui")
    assert response.speech["plain"]["speech"] == "Confirmé"
    first, retry = sent
    assert first["headers"]["Idempotency-Key"] == retry["headers"]["Idempotency-Key"]
    assert first["json"] == retry["json"]


async def test_not_understood(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    """An empty reply gets a clear sentence instead of silence."""
    aioclient_mock.post(f"{BASE}/v1/conversation", json={"reply": "", "changed": False})
    response = await _converse(hass, "blabla")
    assert response.speech["plain"]["speech"] == "Désolé, Lia n'a pas compris cette demande."


@pytest.mark.parametrize(
    ("status", "language", "expected"),
    [
        (401, "en", "The Lia token was rejected"),
        (500, "en", "Lia could not answer right now"),
        (503, "fr", "Lia ne peut pas répondre pour le moment"),
    ],
)
async def test_errors(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    status: int,
    language: str,
    expected: str,
) -> None:
    """Failures produce an error response, never an invented answer."""
    aioclient_mock.post(f"{BASE}/v1/conversation", status=status)
    response = await _converse(hass, "x", language=language)
    assert response.response_type is intent.IntentResponseType.ERROR
    assert response.speech["plain"]["speech"].startswith(expected)


async def test_error_details_not_spoken(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Error details and internal URLs are logged, never spoken."""
    aioclient_mock.post(
        f"{BASE}/v1/conversation", status=422, json={"detail": f"boom at {BASE}/internal"}
    )
    response = await _converse(hass, "x", language="en")
    speech = response.speech["plain"]["speech"]
    assert response.response_type is intent.IntentResponseType.ERROR
    assert "lia:8000" not in speech and "422" not in speech and "boom" not in speech
    assert "boom" in caplog.text


async def test_the_conversation_of_lia_s_card_is_sent(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker, init_integration: MockConfigEntry
) -> None:
    """Lia's card names its conversation (``lia-``): Lia answers in it."""
    aioclient_mock.post(f"{BASE}/v1/conversation", json={"reply": "Oui."})
    result = await conversation.async_converse(
        hass, "message", "lia-0a1b", Context(), language="fr", agent_id=AGENT
    )
    assert result.conversation_id == "lia-0a1b"
    sent = calls(aioclient_mock, "POST", "/v1/conversation")[-1]
    assert sent[2] == {"text": "message", "conversation_id": "lia-0a1b"}
