"""Constants for the Lia integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "lia"
LOGGER = logging.getLogger(__package__)

CONF_LLM_MODEL: Final = "llm_model"
"""Not stored in the entry: Lia holds the choice (GET/PUT /v1/llm)."""
EVENT_REPLY: Final = "lia_reply"
"""Fired after each reply, with ``servers`` (the MCP servers of the turn) and ``reply`` (Lia's
response): the integration of a service listens and acts on its own (refresh after a change)."""

DEFAULT_TIMEOUT_SECONDS: Final = 15
LLM_PROBE_SECONDS: Final = 40
"""Lia tests the chosen model with one short request before saving it."""
CONVERSATION_TIMEOUT_SECONDS: Final = 150
"""Lia stops starting model calls after 60 s; a long last call to a server and the final answer
still fit: the user hears the real outcome."""

CARD_URL: Final = "/lia_static/lia-card.js"
"""Lia's card (custom:lia-card), loaded on every dashboard page."""
CONVERSATION_PREFIX: Final = "lia-"
"""The ids of Lia's conversations, as its card makes them; Assist's dialog uses ULIDs."""
