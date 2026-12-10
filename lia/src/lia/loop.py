"""The conversation loop: the model interprets the user's words and chooses tools, the MCP server
that leads the turn runs them and keeps every rule of the turn (``server.py``).

The loop only orders the calls and chooses the end: a wall-clock budget (no new model call once
spent), the user's decisions first in an answer (tools marked ``lia/first``), and the turn ended
by the server with the model's text (``finish``) or an interruption (``abort``). A call can end the
turn itself (a request paused or resumed): its reply is the answer. When the model is
unavailable (not configured, outage, refusal), the turn is left unfinished: the server keeps nothing
of it, and the caller reports the outage.
"""

import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

CONVERSATION_BUDGET_SECONDS = 90.0
"""No new model call after this; Home Assistant waits 150 s (one re-plan + the answer still fit).
60 s ran out on 10/12 (a journey question: six model calls, two of them 15-21 s)."""
MIN_CALL_SECONDS = 5.0
MAX_TOOL_RESULT_CHARS = 30_000


class LLMUnavailableError(RuntimeError):
    """The model could not answer (no key, outage, refusal): reported to the user."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass(slots=True)
class ModelTurn:
    """One model answer, provider-neutral."""

    calls: list[ToolCall]
    text: str = ""
    refused: bool = False
    truncated: bool = False


class ChatModel(Protocol):
    """What the loop needs from a provider. ``conversation`` is provider-specific state
    (including the model chosen for the whole request); ``step`` appends the model's answer to
    it unchanged (thought signatures, tool ids)."""

    def open(self, history: list[dict[str, str]], text: str) -> Any: ...

    async def step(self, conversation: Any, seconds: float) -> ModelTurn: ...

    def add_results(
        self, conversation: Any, results: list[tuple[ToolCall, dict[str, Any]]]
    ) -> None: ...


Reply = dict[str, Any]
"""The response of a turn, as Home Assistant reads it (``POST /v1/conversation``)."""


class TurnPort(Protocol):
    """A turn of the server, kept between calls (its MCP server, or in memory in tests)."""

    def prompt(self) -> str: ...

    async def act(self, call: ToolCall, calls: int) -> dict[str, Any]:
        """The outcome the model reads, or the reply that ends the turn (then ``ended``)."""
        ...

    def ended(self) -> bool: ...

    async def finish(self, text: str, said: list[str]) -> Reply: ...

    async def abort(self, reason: str) -> Reply: ...


def dump_result(result: dict[str, Any]) -> str:
    text = json.dumps(result, ensure_ascii=False, default=str)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        return json.dumps(
            {
                "ok": result.get("ok"),
                "truncated": True,
                "detail": "résultat trop volumineux : affinez la période ou le filtre",
            }
        )
    return text


class ToolLoopAssistant:
    """The single conversation loop, whatever the model provider: a wall-clock budget (no new
    model call once spent), every action through the server's turn, honest partial answers."""

    def __init__(
        self,
        chat: ChatModel,
        *,
        first: frozenset[str],
        budget_seconds: float = CONVERSATION_BUDGET_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._model = chat
        self._first = first
        self._budget = budget_seconds
        self._clock = clock

    async def reply(self, turn: TurnPort, history: list[dict[str, str]]) -> Reply:
        conversation = self._model.open(history, turn.prompt())
        deadline = self._clock() + self._budget
        while True:
            remaining = deadline - self._clock()
            if remaining < MIN_CALL_SECONDS:
                return await turn.abort("je manque de temps pour finir")
            answer = await self._model.step(conversation, remaining)
            if answer.refused:
                raise LLMUnavailableError("demande refusée par le modèle")
            if answer.truncated:
                return await turn.abort("réponse du modèle tronquée")
            if not answer.calls:
                if not answer.text.strip():
                    return await turn.abort("le modèle n'a pas formulé de réponse")
                said = [message["content"] for message in history]
                return await turn.finish(answer.text.strip(), said)
            results = []
            # The user's decisions first, before the changes this step prepares.
            for call in sorted(answer.calls, key=lambda call: call.name not in self._first):
                outcome = await turn.act(call, len(answer.calls))
                if turn.ended():
                    return outcome
                results.append((call, outcome))
            self._model.add_results(conversation, results)
