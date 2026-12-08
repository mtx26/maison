"""Lia's API for Home Assistant (bearer token ``lia_ha_token``).

- ``POST /v1/conversation``: one message (text or voice through Assist). The MCP server that
  leads the turn runs it and keeps its rules; Lia holds the conversation with Gemini (the
  person's conversations, model). An ``Idempotency-Key`` is relayed to the server, which keeps
  the reply with its effects: same key, same reply; another message, 409. When Gemini is
  unavailable the reply says so and nothing was changed; when the server is unreachable, 503.
  The reply is the server's, with ``servers``: the servers of the turn (Home Assistant tells
  their integrations).
- ``GET`` / ``PUT /v1/llm``: the Gemini model in use and the models of the Vertex AI project
  (listed at most once an hour); a choice is probed with a minimal request first.
- ``GET /v1/conversations?user_id=``: the person's conversations, the last one used first (Lia's
  card lists them); ``GET /v1/history?user_id=&conversation_id=``: every message of one (the
  person's last one without ``conversation_id``), the card shows them when it opens it.

A person has several conversations, like a chatbot (the user's request of 08/12). Lia's card
names each (``lia-`` and hexadecimal); a message without one (Assist's dialog, voice) continues
the person's last conversation. The conversation is the thread at the server too: a request
waiting for an answer is answered in the conversation where it was asked (the user's choice of
08/12).
"""

import asyncio
import hmac
import logging
import time
from collections import defaultdict
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager, AsyncExitStack
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mcp import MCPError
from pydantic import BaseModel, ConfigDict, Field

from lia import __version__
from lia.config import Settings
from lia.gemini import GeminiChat, build_client, list_models
from lia.loop import ChatModel, LLMUnavailableError, Reply, ToolLoopAssistant
from lia.server import (
    KeyReusedError,
    Message,
    ServerSession,
    ServerTurn,
    ServerUnavailableError,
    Tools,
    connect,
    merge,
    shown,
)
from lia.store import Store, new_conversation, user_scope

logger = logging.getLogger(__name__)
LIST_TTL_SECONDS = 3600
PROBE_TIMEOUT_MS = 20_000
NAME_LENGTH = 100
"""Longest conversation and user identifiers."""

Connect = Callable[[str, str, str, float], AbstractAsyncContextManager[ServerSession]]


class ConversationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1)
    # The conversation (Lia's card); without one, the person's last conversation.
    conversation_id: str | None = Field(default=None, min_length=1, max_length=NAME_LENGTH)
    # The Home Assistant user; without one, the server's default user.
    user_id: str | None = Field(default=None, min_length=1, max_length=NAME_LENGTH)


class ModelChoice(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str | None = Field(pattern=r"^[a-z0-9][a-z0-9.-]{2,60}$")


def unavailable(reason: str) -> Reply:
    """Gemini could not answer: nothing was changed, the user is told so."""
    return {
        "reply": f"Je ne peux pas traiter la demande pour l'instant : {reason}. Rien n'a été "
        "modifié ; réessayez dans un moment.",
        "used_llm": False,
        "operations": [],
        "changed": False,
        "status": "interrupted",
        "error": "llm_unavailable",
    }


def create_app(
    settings: Settings,
    *,
    gemini: Any | None = None,
    server: Connect = connect,
    chat: Callable[[Any, Tools, str], ChatModel] = GeminiChat,
) -> FastAPI:
    """Lia's app; ``gemini`` (a Gen AI client) defaults to the one of ``settings``, ``chat``
    builds the model of a message (client, the server's tools, model name)."""
    app = FastAPI(title="Lia", version=__version__, docs_url=None, redoc_url=None, openapi_url=None)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    store = Store(settings.data_dir / "lia.sqlite3")
    client = gemini if gemini is not None else build_client(settings)
    locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
    listed: list[tuple[float, list[str]]] = []
    bearer = HTTPBearer(auto_error=False)
    expected = settings.ha_token.get_secret_value().encode()

    def require_token(
        credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    ) -> None:
        given = b"" if credentials is None else credentials.credentials.encode("latin-1", "replace")
        if not given or not hmac.compare_digest(given, expected):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                "invalid or missing token",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.post("/v1/conversation", dependencies=[Depends(require_token)])
    async def conversation(
        body: ConversationIn, idempotency_key: Annotated[str | None, Header()] = None
    ) -> Reply:
        scope = user_scope(body.user_id)
        async with locks[scope]:  # one message at a time per person
            thread = body.conversation_id or store.latest(scope) or new_conversation()
            try:
                reply = await _turn(body, idempotency_key or None, scope, thread)
            except LLMUnavailableError as exc:
                logger.warning("assistant unavailable: %s", exc)
                return unavailable(str(exc))
            except KeyReusedError as exc:
                raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
            except ServerUnavailableError as exc:
                logger.warning("server unavailable: %s", exc)
                raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(exc)) from exc
        return reply

    async def _turn(body: ConversationIn, key: str | None, scope: str, thread: str) -> Reply:
        async with AsyncExitStack() as stack:
            sessions: dict[str, tuple[ServerSession, Tools]] = {}
            unreachable: list[str] = []
            for name, url in settings.servers.items():
                token = settings.server_tokens[name].get_secret_value()
                timeout = settings.call_timeout_seconds
                try:
                    session = await stack.enter_async_context(
                        server(name, str(url), token, timeout)
                    )
                    sessions[name] = (session, await session.tools())
                except (ServerUnavailableError, MCPError) as exc:  # its tools could not be listed
                    logger.warning("server %s unavailable: %s", name, exc)
                    unreachable.append(name)
            if not sessions:
                raise ServerUnavailableError(", ".join(unreachable) + " injoignable")
            leads = [name for name, (_, tools) in sessions.items() if tools.leads]
            for name in leads[1:]:  # its tools need its own turn
                logger.warning("server %s left out: %s already leads the turn", name, leads[0])
                del sessions[name]
            tools = merge({name: tools for name, (_, tools) in sessions.items()}, unreachable)
            lead: ServerTurn | None = None
            if leads:
                session, lead_tools = sessions[leads[0]]
                started = await session.start(body.text, thread, body.user_id, key, lead_tools)
                if isinstance(started, dict):  # already answered (the history has it)
                    return shown(started, [leads[0]])
                lead = started
            if client is None:
                raise LLMUnavailableError(
                    "assistant Gemini non configuré (compte de service Vertex AI)"
                )
            owner: dict[str, tuple[str, ServerSession]] = {}
            for name, (session, server_tools) in sessions.items():  # as merge: the first serves
                for tool in server_tools.tools:
                    owner.setdefault(tool["name"], (name, session))
            plain = {tool: session for tool, (name, session) in owner.items() if name not in leads}
            turn = Message(body.text, lead, plain)
            model = chat(client, tools, store.model() or settings.llm_model)
            history = store.history(scope, thread)
            reply = await ToolLoopAssistant(model, first=tools.first).reply(turn, history)
        store.remember(scope, thread, body.text, str(reply["reply"]), reply.get("display"))
        return reply

    def models() -> list[str]:
        if listed and time.monotonic() - listed[0][0] < LIST_TTL_SECONDS:
            return listed[0][1]
        try:
            found = list_models(client)
        except Exception as exc:  # listing is a convenience: never block the setting on it
            logger.warning("LLM model listing failed: %s", type(exc).__name__)
            return []
        listed[:] = [(time.monotonic(), found)]
        return found

    def state() -> dict[str, Any]:
        default = settings.llm_model
        if client is None:
            return {"enabled": False, "model": None, "default": default, "models": []}
        current = store.model() or default
        return {
            "enabled": True,
            "model": current,
            "default": default,
            "models": sorted({*models(), current, default}),
        }

    @app.get("/v1/conversations", dependencies=[Depends(require_token)])
    def conversations(
        user_id: Annotated[str, Query(min_length=1, max_length=NAME_LENGTH)],
    ) -> dict[str, Any]:
        """The person's conversations, the last one used first (id, title, last message)."""
        return {"conversations": store.conversations(user_scope(user_id))}

    @app.get("/v1/history", dependencies=[Depends(require_token)])
    def history(
        user_id: Annotated[str, Query(min_length=1, max_length=NAME_LENGTH)],
        conversation_id: Annotated[str | None, Query(min_length=1, max_length=NAME_LENGTH)] = None,
    ) -> dict[str, Any]:
        """Every message of the conversation (the person's last one without
        ``conversation_id``; none yet: null), oldest first, a reply with its blocks: what Lia's
        card shows (the Assist dialog shows no earlier message)."""
        scope = user_scope(user_id)
        thread = conversation_id or store.latest(scope)
        messages = [] if thread is None else store.messages(scope, thread)
        return {"conversation_id": thread, "messages": messages}

    @app.get("/v1/llm", dependencies=[Depends(require_token)])
    def llm_state() -> dict[str, Any]:
        return state()

    @app.put("/v1/llm", dependencies=[Depends(require_token)])
    def choose_model(body: ModelChoice) -> dict[str, Any]:
        from google.genai import types

        if client is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "aucun LLM configuré sur le serveur")
        name = body.model or settings.llm_model
        if name != settings.llm_model and name not in models():
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, f"modèle inconnu du projet : {name}"
            )
        try:
            client.models.generate_content(
                model=name,
                contents="Réponds : ok",
                config=types.GenerateContentConfig(
                    max_output_tokens=8, http_options=types.HttpOptions(timeout=PROBE_TIMEOUT_MS)
                ),
            )
        except Exception as exc:
            code = getattr(exc, "code", None)
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT,
                f"modèle inaccessible pour ce projet ({code or type(exc).__name__}) : {name}",
            ) from exc
        store.choose_model(body.model)
        logger.info("llm model chosen: %s", name)
        return state()

    return app
