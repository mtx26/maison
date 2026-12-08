"""The MCP servers of a message, through the official ``mcp`` client.

Each server serves its instructions and tools. A server may lead the turn: it serves the
turn's own tools too (``_meta`` ``lia/protocol``: ``start_turn``, ``end_turn``,
``interrupt_turn``, never given to the model), writes the prompt and the reply, and keeps its
rules over the whole message. The turn is kept here between calls: ``lia/turn`` goes back with
each call, with ``lia/calls`` (calls in the model's answer); the call that ends the turn receives
``lia/reply``, the response for Home Assistant. The first server (in ``LIA_SERVERS`` order) with
these tools leads; another one is left out (its tools need its turn). The tools of the other
servers are plain calls; a result's ``_meta`` ``lia/changed`` says it changed something, and its
``lia/display`` gives blocks to show beside the text (as the leading server's reply ``display``):
``{"element", "title", "text", "data", "actions"}``, drawn by the element a service's Home
Assistant integration defines, else by ``text``. Tools marked ``lia/first`` run before the
others of an answer.
"""

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, cast

import httpx2
from mcp import Client, MCPError
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, RequestParamsMeta

from lia.loop import Reply, ToolCall

TURN, CALLS, REPLY, CHANGED = "lia/turn", "lia/calls", "lia/reply", "lia/changed"
DISPLAY = "lia/display"
CONFLICT = "idempotency key already used"
logger = logging.getLogger(__name__)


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
    leads: bool = False
    """The server serves the turn's own tools (``lia/protocol``)."""


@dataclass(frozen=True, slots=True)
class Outcome:
    """A plain call's outcome (``ServerSession.call``)."""

    result: dict[str, Any]
    changed: bool = False
    display: list[dict[str, Any]] = field(default_factory=list)


def _text(result: CallToolResult) -> str:
    return " ".join(getattr(part, "text", "") for part in result.content).strip()


class ServerTurn:
    """A turn of the server kept by Lia (``loop.TurnPort``)."""

    def __init__(
        self, name: str, client: Client, prompt: str, turn: Any, served: frozenset[str]
    ) -> None:
        self.name, self._name, self._client = name, name, client
        self._prompt, self._turn, self._served = prompt, turn, served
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
        self.name, self._name, self._client = name, name, client

    async def tools(self) -> Tools:
        listed = (await self._client.list_tools()).tools
        served = [tool for tool in listed if not (tool.meta or {}).get("lia/protocol")]
        return Tools(
            leads=len(served) < len(listed),
            instructions=self._client.instructions or "",
            tools=[
                {"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                for t in served
            ],
            first=frozenset(t.name for t in served if (t.meta or {}).get("lia/first")),
        )

    async def call(self, name: str, arguments: dict[str, Any]) -> Outcome:
        """A plain call (a server that does not lead the turn): the outcome the model reads,
        whether the server says it changed something, and its blocks to show."""
        try:
            result = await self._client.call_tool(name, arguments)
        except MCPError as exc:
            return Outcome({"ok": False, "error": f"{self._name} : {exc}"})
        if result.is_error:
            return Outcome({"ok": False, "error": _text(result) or f"erreur de {self._name}"})
        meta = result.meta or {}
        return Outcome(
            dict(result.structured_content or {"ok": True, "text": _text(result)}),
            changed=bool(meta.get(CHANGED)),
            display=list(meta.get(DISPLAY) or []),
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


class Message:
    """The turn of one message over the servers of Lia (``loop.TurnPort``): the leading server's
    turn when there is one, and the plain tools of the others."""

    def __init__(self, text: str, lead: ServerTurn | None, plain: dict[str, ServerSession]) -> None:
        self._text, self._lead, self._plain = text, lead, plain
        self._changed = False
        self._display: list[dict[str, Any]] = []
        self.servers: list[str] = [lead.name] if lead is not None else []
        """The servers of the turn: the leading one, then those called."""

    def prompt(self) -> str:
        return self._lead.prompt() if self._lead is not None else self._text

    def ended(self) -> bool:
        return self._lead is not None and self._lead.ended()

    async def act(self, call: ToolCall, calls: int) -> dict[str, Any]:
        session = self._plain.get(call.name)
        if session is not None:
            if session.name not in self.servers:
                self.servers.append(session.name)
            plain = await session.call(call.name, call.arguments)
            self._changed |= plain.changed
            self._display += [{**block, "server": session.name} for block in plain.display]
            return plain.result
        if self._lead is not None:
            outcome = await self._lead.act(call, calls)
            return self.shown(outcome) if self.ended() else outcome  # the turn's reply
        return {"ok": False, "error": f"opération inconnue : {call.name}"}

    async def finish(self, text: str, said: list[str]) -> Reply:
        if self._lead is not None:
            return self.shown(await self._lead.finish(text, said))
        reply = {"reply": text, "used_llm": True, "changed": self._changed, "status": "completed"}
        return self.shown(reply)

    async def abort(self, reason: str) -> Reply:
        if self._lead is not None:
            return self.shown(await self._lead.abort(reason))
        return self.shown(
            {
                "reply": f"Je n'ai pas pu terminer : {reason}.",
                "used_llm": True,
                "changed": self._changed,
                "status": "interrupted",
            }
        )

    def shown(self, reply: Reply) -> Reply:
        """The reply with the servers and blocks of the turn; ``changed`` also when a plain
        call changed something (the leading server knows only its own changes)."""
        changed = bool(reply.get("changed")) or self._changed
        return shown({**reply, "changed": changed}, self.servers, self._display)


def shown(reply: Reply, servers: list[str], more: Sequence[dict[str, Any]] = ()) -> Reply:
    """The reply with the servers of the turn and every block to show, each with its server:
    the reply's own first (written by the leading server, ``servers[0]``), then ``more``."""
    own = [{**block, "server": servers[0]} for block in reply.get("display", [])]
    display = own + list(more)
    return {**reply, "servers": servers, **({"display": display} if display else {})}


IDENTITY = (
    "Tu es Lia, l'assistant de la maison. Tu aides la personne avec les services ci-dessous, par "
    "leurs outils ; leurs consignes s'appliquent à ces services. Ne te présente pas à "
    "chaque réponse."
)
"""Who the model is: Lia, whatever the services (each describes itself, not the assistant)."""


def merge(tools: dict[str, Tools], unreachable: list[str]) -> Tools:
    """What the model receives: Lia's identity, then from all the servers their instructions
    (one server: as it is), their tools (a name already served by an earlier server is left
    out), and the servers that could not be reached for this message."""
    parts = [IDENTITY] + (
        [t.instructions for t in tools.values()]
        if len(tools) == 1
        else [f"## {name}\n{t.instructions}" for name, t in tools.items()]
    )
    if unreachable:
        parts.append(
            "Services injoignables pour ce message : "
            + ", ".join(unreachable)
            + ". Dis-le si la demande en dépend."
        )
    seen: set[str] = set()
    first: set[str] = set()
    merged: list[dict[str, Any]] = []
    for name, server_tools in tools.items():
        for tool in server_tools.tools:
            if tool["name"] in seen:
                logger.warning(
                    "tool %s of server %s left out: name already served", tool["name"], name
                )
                continue
            seen.add(tool["name"])
            merged.append(tool)
            if tool["name"] in server_tools.first:
                first.add(tool["name"])
    return Tools(
        instructions="\n\n".join(p for p in parts if p), tools=merged, first=frozenset(first)
    )
