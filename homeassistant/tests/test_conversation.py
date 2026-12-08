"""Conversation agent tests (Lia mocked): the behaviour of Tempo's agent, through Lia."""

from __future__ import annotations

import pytest
from homeassistant.components import conversation
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service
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


@pytest.mark.parametrize(
    ("answer", "refreshed"),
    [
        ({"reply": "Prochain départ à 09:10.", "changed": False}, False),
        ({"reply": "Tâche ajoutée.", "changed": True}, True),
        ({"reply": "Aperçu à confirmer.", "changed": False, "proposal_id": "p1"}, True),
    ],
)
async def test_the_reply_is_spoken_and_tempo_refreshed_after_a_change(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    init_integration: MockConfigEntry,
    answer: dict[str, object],
    refreshed: bool,
) -> None:
    """Lia's reply is spoken; after a change or a preview, Tempo's entities are refreshed at
    once (``homeassistant.update_entity``), as Tempo's agent refreshed its coordinator."""
    registry = er.async_get(hass)
    registry.async_get_or_create("sensor", "tempo", "entry_plan_status")
    registry.async_get_or_create("calendar", "tempo", "entry_calendar")
    updates = async_mock_service(hass, "homeassistant", "update_entity")
    aioclient_mock.post(f"{BASE}/v1/conversation", json={"used_llm": True, **answer})
    response = await _converse(hass, "message")
    assert response.response_type is intent.IntentResponseType.ACTION_DONE
    assert response.speech["plain"]["speech"] == answer["reply"]
    sent = calls(aioclient_mock, "POST", "/v1/conversation")[-1]
    assert sent[2]["text"] == "message" and sent[2]["conversation_id"]
    assert sent[3]["Idempotency-Key"]
    expected = [["sensor.tempo_entry_plan_status", "calendar.tempo_entry_calendar"]]
    assert [sorted(c.data["entity_id"]) for c in updates] == (
        [sorted(expected[0])] if refreshed else []
    )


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
