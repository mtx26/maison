"""Conversation agent: Lia in Assist (``POST /v1/conversation``, the contract of Tempo's agent).

Lia interprets the request with Gemini, Tempo applies it through its business rules, and the
answer is the real outcome. The Assist conversation id is forwarded so follow-ups ("move it to
6 pm") keep their context. This agent never invents an answer: it speaks Lia's ``reply`` or a
generic error message; raw error details and internal URLs are only logged. After a change
(or a preview), Tempo's entities are refreshed at once (``homeassistant.update_entity``).
"""

from __future__ import annotations

from typing import Literal

from homeassistant.components import conversation
from homeassistant.const import ATTR_ENTITY_ID
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import intent
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LiaConfigEntry
from .api import LiaApiClient, LiaAuthError, LiaError
from .const import DOMAIN, LOGGER, TEMPO_DOMAIN

PARALLEL_UPDATES = 1

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "not_understood": "Sorry, Lia did not understand this request.",
        "auth": "The Lia token was rejected; re-authenticate the integration.",
        "error": "Lia could not answer right now. Please try again later.",
    },
    "fr": {
        "not_understood": "Désolé, Lia n'a pas compris cette demande.",
        "auth": "Le jeton de Lia a été refusé ; ré-authentifiez l'intégration.",
        "error": "Lia ne peut pas répondre pour le moment. Réessayez plus tard.",
    },
}


def _messages(language: str | None) -> dict[str, str]:
    return MESSAGES["fr"] if (language or "").lower().startswith("fr") else MESSAGES["en"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LiaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Lia conversation agent."""
    async_add_entities([LiaConversationEntity(entry)])


async def refresh_tempo(hass: HomeAssistant) -> None:
    """Refresh the Tempo integration now: one enabled entity per entry, so its coordinator
    (shared by all the entities of the entry) refreshes once.
    """
    registry = er.async_get(hass)
    first: dict[str | None, str] = {}
    for e in registry.entities.values():
        if e.platform == TEMPO_DOMAIN and e.disabled_by is None:
            first.setdefault(e.config_entry_id, e.entity_id)
    entities = list(first.values())
    if entities:
        await hass.services.async_call(
            "homeassistant", "update_entity", {ATTR_ENTITY_ID: entities}, blocking=True
        )


class LiaConversationEntity(conversation.ConversationEntity):
    """Lia, usable from Assist (text or voice)."""

    _attr_has_entity_name = True
    _attr_translation_key = "assistant"
    _attr_supports_streaming = False

    def __init__(self, entry: LiaConfigEntry) -> None:
        """Initialize the agent."""
        self._client: LiaApiClient = entry.runtime_data
        self._attr_unique_id = f"{entry.entry_id}_assistant"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Lia",
            manufacturer="Lia",
            model="Lia assistant",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def supported_languages(self) -> list[str] | Literal["*"]:
        """French and English (the assistant answers in the user's language)."""
        return ["fr", "en"]

    async def _async_handle_message(
        self,
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
    ) -> conversation.ConversationResult:
        """Send the text to /v1/conversation and speak the reply."""
        texts = _messages(user_input.language)
        try:
            result = await self._client.conversation(
                user_input.text,
                chat_log.conversation_id,
                user_id=user_input.context.user_id,
            )
        except LiaAuthError:
            LOGGER.warning("Lia rejected the token during a conversation request")
            return self._error(user_input, chat_log, texts["auth"])
        except LiaError as err:
            # Details (status, message, URLs) go to the log only, never to speech.
            LOGGER.warning("Lia conversation request failed: %s", err)
            return self._error(user_input, chat_log, texts["error"])

        summary = str(result.get("reply") or "").strip() or texts["not_understood"]
        if result.get("changed") or result.get("proposal_id"):
            await refresh_tempo(self.hass)
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=summary)
        )
        return conversation.async_get_result_from_chat_log(user_input, chat_log)

    @staticmethod
    def _error(
        user_input: conversation.ConversationInput,
        chat_log: conversation.ChatLog,
        message: str,
    ) -> conversation.ConversationResult:
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=message)
        )
        response = intent.IntentResponse(language=user_input.language)
        response.async_set_error(intent.IntentResponseErrorCode.UNKNOWN, message)
        return conversation.ConversationResult(
            response=response, conversation_id=chat_log.conversation_id
        )
