"""Tempo's MCP server for Lia (Tempo's ``api/lia.py``), through the official ``mcp`` client.

Tempo serves the model's instructions and tools, and the turn's own tools (``_meta``
``lia/protocol``, never given to the model). The turn is kept here between calls: ``lia/turn``
goes back with each call, with ``lia/calls`` (calls in the model's answer); the call that ends
the turn receives ``lia/reply``, the response for Home Assistant.
"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, cast

import httpx2
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, RequestParamsMeta

from lia.loop import Reply, ToolCall

TURN, CALLS, REPLY = "lia/turn", "lia/calls", "lia/reply"
CONFLICT = "idempotency key already used"


class TempoUnavailableError(RuntimeError):
    """Tempo could not be reached or failed: nothing of the turn is kept by Tempo."""


class KeyReusedError(RuntimeError):
    """The idempotency key was already used for another message (Home Assistant: 409)."""


@dataclass(frozen=True, slots=True)
class Tools:
    """What the model receives: Tempo's instructions and tools, in Tempo's order."""

    instructions: str
    tools: list[dict[str, Any]]
    first: frozenset[str]
    """Tools run before the others of an answer (the user's decisions)."""


def _text(result: CallToolResult) -> str:
    return " ".join(getattr(part, "text", "") for part in result.content).strip()


class TempoTurn:
    """A turn of Tempo kept by Lia (``loop.TurnPort``)."""

    def __init__(self, client: Client, prompt: str, turn: Any, served: frozenset[str]) -> None:
        self._client, self._prompt, self._turn = client, prompt, turn
        self._served = served
        self._reply: Reply | None = None

    def prompt(self) -> str:
        return self._prompt

    def ended(self) -> bool:
        return self._reply is not None

    async def act(self, call: ToolCall, calls: int) -> dict[str, Any]:
        if call.name not in self._served:  # never the turn's own tools: as Tempo's catalogue
            return {"ok": False, "error": f"opération inconnue : {call.name}"}
        return await self._call(call.name, call.arguments, calls)

    async def finish(self, text: str, said: list[str]) -> Reply:
        return await self._call("end_turn", {"text": text, "said": said})

    async def abort(self, reason: str) -> Reply:
        return await self._call("interrupt_turn", {"reason": reason})

    async def _call(self, name: str, arguments: dict[str, Any], calls: int = 1) -> dict[str, Any]:
        meta = cast(RequestParamsMeta, {TURN: self._turn, CALLS: calls})
        result = await self._client.call_tool(name, arguments, meta=meta)
        if result.is_error:  # the turn itself was refused (never an outcome of the model)
            detail = _text(result)
            if CONFLICT in detail:
                raise KeyReusedError(detail)
            raise TempoUnavailableError(detail or "erreur de Tempo")
        more = result.meta or {}
        if REPLY in more:
            self._reply = dict(more[REPLY])
            return self._reply
        self._turn = more[TURN]
        return dict(result.structured_content or {})


class TempoSession:
    """One connection to Tempo's MCP server, for one message."""

    def __init__(self, client: Client) -> None:
        self._client = client

    async def tools(self) -> Tools:
        listed = (await self._client.list_tools()).tools
        served = [tool for tool in listed if not (tool.meta or {}).get("lia/protocol")]
        return Tools(
            instructions=self._client.instructions or "",
            tools=[
                {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                for t in served
            ],
            first=frozenset(t.name for t in served if (t.meta or {}).get("lia/first")),
        )

    async def start(
        self, text: str, conversation_id: str, user_id: str, key: str | None, tools: Tools
    ) -> TempoTurn | Reply:
        """The turn of the message, or the reply Tempo already gave for ``key``."""
        arguments: dict[str, Any] = {
            "text": text,
            "conversation_id": conversation_id,
            "user_id": user_id,
        }
        if key is not None:
            arguments["idempotency_key"] = key
        result = await self._client.call_tool("start_turn", arguments)
        if result.is_error:
            detail = _text(result)
            if CONFLICT in detail:
                raise KeyReusedError(detail)
            raise TempoUnavailableError(detail or "erreur de Tempo")
        more = result.meta or {}
        if REPLY in more:
            return dict(more[REPLY])
        prompt = str((result.structured_content or {}).get("prompt", ""))
        served = frozenset(tool["name"] for tool in tools.tools)
        return TempoTurn(self._client, prompt, more[TURN], served)


@asynccontextmanager
async def connect(url: str, token: str, timeout: float) -> AsyncIterator[TempoSession]:
    """A session with Tempo's MCP server at ``url`` (its ``/mcp``), with Lia's token."""
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
    try:
        async with Client(streamable_http_client(f"{url}/mcp", http_client=http)) as client:
            yield TempoSession(client)
    except BaseExceptionGroup as group:  # the client's task group wraps what the body raised
        raise _single(group) from None
    except (httpx2.HTTPError, OSError) as exc:
        raise TempoUnavailableError(f"Tempo injoignable ({type(exc).__name__})") from exc


def _single(error: BaseException) -> BaseException:
    """The one error inside nested groups (``error`` itself when there are several)."""
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    if isinstance(error, httpx2.HTTPError | OSError | MCPError):
        return TempoUnavailableError(f"Tempo injoignable ({type(error).__name__})")
    return error
