"""An MCP server that leads Lia's turn, through the official ``mcp`` client.

The server serves the model's instructions and tools, and the turn's own tools (``_meta``
``lia/protocol``: ``start_turn``, ``end_turn``, ``interrupt_turn``, never given to the model).
The turn is kept here between calls: ``lia/turn`` goes back with each call, with ``lia/calls``
(calls in the model's answer); the call that ends the turn receives ``lia/reply``, the response
for Home Assistant. Tools marked ``lia/first`` run before the others of an answer.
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


class ServerUnavailableError(RuntimeError):
    """The server could not be reached or failed: it keeps nothing of the turn."""


class KeyReusedError(RuntimeError):
    """The idempotency key was already used for another message (Home Assistant: 409)."""


@dataclass(frozen=True, slots=True)
class Tools:
    """What the model receives: the server's instructions and tools, in its order."""

    instructions: str
    tools: list[dict[str, Any]]
    first: frozenset[str]
    """Tools run before the others of an answer (the user's decisions)."""


def _text(result: CallToolResult) -> str:
    return " ".join(getattr(part, "text", "") for part in result.content).strip()


class ServerTurn:
    """A turn of the server kept by Lia (``loop.TurnPort``)."""

    def __init__(
        self, name: str, client: Client, prompt: str, turn: Any, served: frozenset[str]
    ) -> None:
        self._name, self._client, self._prompt, self._turn = name, client, prompt, turn
        self._served = served
        self._reply: Reply | None = None

    def prompt(self) -> str:
        return self._prompt

    def ended(self) -> bool:
        return self._reply is not None

    async def act(self, call: ToolCall, calls: int) -> dict[str, Any]:
        if call.name not in self._served:  # never the turn's own tools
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
            raise _refused(self._name, detail)
        more = result.meta or {}
        if REPLY in more:
            self._reply = dict(more[REPLY])
            return self._reply
        self._turn = more[TURN]
        return dict(result.structured_content or {})


class ServerSession:
    """One connection to the server, for one message."""

    def __init__(self, name: str, client: Client) -> None:
        self._name, self._client = name, client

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
        self, text: str, conversation_id: str, user_id: str | None, key: str | None, tools: Tools
    ) -> ServerTurn | Reply:
        """The turn of the message, or the reply the server already gave for ``key``."""
        arguments: dict[str, Any] = {"text": text, "conversation_id": conversation_id}
        if user_id is not None:  # else the server's own default user
            arguments["user_id"] = user_id
        if key is not None:
            arguments["idempotency_key"] = key
        result = await self._client.call_tool("start_turn", arguments)
        if result.is_error:
            raise _refused(self._name, _text(result))
        more = result.meta or {}
        if REPLY in more:
            return dict(more[REPLY])
        prompt = str((result.structured_content or {}).get("prompt", ""))
        served = frozenset(tool["name"] for tool in tools.tools)
        return ServerTurn(self._name, self._client, prompt, more[TURN], served)


def _refused(name: str, detail: str) -> RuntimeError:
    if CONFLICT in detail:
        return KeyReusedError(detail)
    return ServerUnavailableError(detail or f"erreur de {name}")


@asynccontextmanager
async def connect(name: str, url: str, token: str, timeout: float) -> AsyncIterator[ServerSession]:
    """A session with the MCP server ``name`` at ``url`` (its MCP endpoint), with its token."""
    http = httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=timeout)
    try:
        async with Client(streamable_http_client(url, http_client=http)) as client:
            yield ServerSession(name, client)
    except BaseExceptionGroup as group:  # the client's task group wraps what the body raised
        raise _single(name, group) from None
    except (httpx2.HTTPError, OSError) as exc:
        raise ServerUnavailableError(f"{name} injoignable ({type(exc).__name__})") from exc


def _single(name: str, error: BaseException) -> BaseException:
    """The one error inside nested groups (``error`` itself when there are several)."""
    while isinstance(error, BaseExceptionGroup) and len(error.exceptions) == 1:
        error = error.exceptions[0]
    if isinstance(error, httpx2.HTTPError | OSError | MCPError):
        return ServerUnavailableError(f"{name} injoignable ({type(error).__name__})")
    return error
