"""Conversation agent: Lia in Assist (``POST /v1/conversation``).

Lia interprets the request with Gemini, the services behind it (their MCP servers) apply it
through their own rules, and the answer is the real outcome. This agent never invents an answer:
it speaks Lia's ``reply`` or a generic error message; raw error details and internal URLs are
only logged. After each reply it fires ``lia_reply`` with the servers of the turn: the
integration of each service acts on its own (refreshes its entities after a change, for
example); this agent knows none of them.
"""

from __future__ import annotations

from typing import Literal

from homeassistant.components import conversation
from homeassistant.core import HomeAssistant
from homeassistant.helpers import intent
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import LiaConfigEntry
from .api import LiaApiClient, LiaAuthError, LiaError
from .const import CONVERSATION_PREFIX, DOMAIN, EVENT_REPLY, LOGGER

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


def lia_conversation(conversation_id: str) -> str | None:
    """The Lia conversation of an Assist chat: the one Lia's card names (``lia-``); none for
    Assist's dialog (a new ULID each time it opens), which continues the person's last
    conversation."""
    return conversation_id if conversation_id.startswith(CONVERSATION_PREFIX) else None


def _messages(language: str | None) -> dict[str, str]:
    return MESSAGES["fr"] if (language or "").lower().startswith("fr") else MESSAGES["en"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: LiaConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the Lia conversation agent."""
    async_add_entities([LiaConversationEntity(entry)])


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
                lia_conversation(chat_log.conversation_id),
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
        if result.get("servers"):
            self.hass.bus.async_fire(
                EVENT_REPLY,
                {"servers": list(result["servers"]), "reply": result},
                context=user_input.context,
            )
        chat_log.async_add_assistant_content_without_tools(
            conversation.AssistantContent(agent_id=user_input.agent_id, content=summary)
        )
        answer = conversation.async_get_result_from_chat_log(user_input, chat_log)
        if result.get("display"):  # the blocks the services show, for Lia's card
            answer.response.async_set_speech(
                summary, extra_data={"display": list(result["display"])}
            )
        return answer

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
