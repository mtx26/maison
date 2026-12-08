"""Constants for the Lia integration."""

from __future__ import annotations

import logging
from typing import Final

DOMAIN: Final = "lia"
LOGGER = logging.getLogger(__package__)

CONF_LLM_MODEL: Final = "llm_model"
"""Not stored in the entry: Lia holds the choice (GET/PUT /v1/llm)."""
TEMPO_DOMAIN: Final = "tempo"
"""The Tempo integration, whose entities are refreshed after a change made through Lia."""

DEFAULT_TIMEOUT_SECONDS: Final = 15
LLM_PROBE_SECONDS: Final = 40
"""Lia tests the chosen model with one short request before saving it."""
CONVERSATION_TIMEOUT_SECONDS: Final = 150
"""Lia stops starting model calls after 60 s; one re-plan and the final answer still fit: the
user hears the real outcome, never a client timeout."""
