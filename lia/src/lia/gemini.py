"""Gemini on Google Cloud Vertex AI as the model of the conversation (``loop.ChatModel``).

``build_client``: Google Gen AI SDK on Vertex AI, service-account credentials, billed by the
Google Cloud project; ``None`` when Vertex AI is not configured (the conversation then reports
that Gemini is unavailable). The instructions and tools are the server's (``server.Tools``)."""

import json
import logging
import time
from dataclasses import dataclass
from typing import Any

import httpx2

from lia.config import Settings
from lia.loop import LLMUnavailableError, ModelTurn, ToolCall, dump_result
from lia.server import Tools

logger = logging.getLogger(__name__)

VERTEX_ACCESS_DENIED = "accès Vertex AI refusé (compte de service)"
"""Reason reported when Vertex AI refuses the service account (HTTP 401/403, token refresh)."""
GEMINI_BLOCKED = frozenset(
    {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII", "RECITATION", "IMAGE_SAFETY"}
)
"""Finish reasons meaning the model declined: a refusal (reported to the user)."""
NOT_TEXT_MODELS = (
    "tts",
    "image",
    "embedding",
    "live",
    "transcribe",
    "translate",
    "audio",
    "banana",
    "omni",
    "-exp-",
)
"""Name fragments of Gemini models that are not plain text-generation/tool-use models."""
VERTEX_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)


def build_client(settings: Settings) -> Any | None:
    """Google Gen AI client on Vertex AI, or None when the project id or the service-account
    key file is missing (logged: Lia then reports that Gemini is unavailable)."""
    path = settings.vertex_credentials_file
    if settings.vertex_project_id is None or not path.is_file():
        logger.warning(
            "LLM disabled: Vertex AI needs LIA_VERTEX_PROJECT_ID and the service-account "
            "key file (secret lia_gcp_credentials)"
        )
        return None
    from google import genai
    from google.oauth2 import service_account

    credentials = service_account.Credentials.from_service_account_file(  # type: ignore[no-untyped-call]
        str(path), scopes=list(VERTEX_SCOPES)
    )
    return genai.Client(
        vertexai=True,
        project=settings.vertex_project_id,
        location=settings.vertex_region,
        credentials=credentials,
    )


def log_usage(purpose: str, model: str, response: Any, started: float) -> None:
    """One line per model call: tokens (prompt, of which served from Gemini's implicit cache,
    output, thinking) and latency. Never the prompt, the answer or tool arguments."""
    usage = getattr(response, "usage_metadata", None)

    def count(name: str) -> int:
        return int(getattr(usage, name, None) or 0)

    logger.info(
        "llm usage purpose=%s model=%s latency_ms=%d prompt=%d cached=%d output=%d thoughts=%d",
        purpose,
        model,
        round((time.monotonic() - started) * 1000),
        count("prompt_token_count"),
        count("cached_content_token_count"),
        count("candidates_token_count"),
        count("thoughts_token_count"),
    )


def selectable_models(names: list[str]) -> list[str]:
    """Gemini text-generation models (2.x and later) among ``names``, sorted."""
    keep = {
        name
        for name in names
        if name.startswith("gemini-")
        and not name.startswith("gemini-1.")
        and not any(fragment in name for fragment in NOT_TEXT_MODELS)
    }
    return sorted(keep)


def list_models(client: Any) -> list[str]:
    """Selectable Gemini models visible to the Vertex AI project."""
    listed = client.models.list(config={"query_base": True, "page_size": 100})
    return selectable_models([str(m.name).rsplit("/", 1)[-1] for m in listed])


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """JSON Schema with ``$ref`` to ``$defs`` resolved in place (Pydantic emits them for nested
    models; function declarations are safest without references)."""
    defs = schema.get("$defs", {})

    def resolve(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return resolve(defs[node["$ref"].rsplit("/", 1)[-1]])
            return {k: resolve(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [resolve(v) for v in node]
        return node

    resolved: dict[str, Any] = resolve(schema)
    return resolved


@dataclass(slots=True)
class GeminiConversation:
    contents: list[Any]
    model: str


class GeminiChat:
    """The model of one message: the server's instructions and tools, the model chosen."""

    def __init__(self, client: Any, tools: Tools, model: str) -> None:
        from google.genai import types

        self._client = client
        self._types = types
        self._model = model
        self._instructions = tools.instructions
        # In the server's order: every request starts with the same instructions and tools, which
        # Gemini's implicit context cache reuses.
        self._tools = [
            types.Tool(
                function_declarations=[
                    types.FunctionDeclaration(
                        name=t["name"],
                        description=t["description"],
                        parameters_json_schema=inline_refs(t["input_schema"]),
                    )
                    for t in tools.tools
                ]
            )
        ]

    def open(self, history: list[dict[str, str]], text: str) -> GeminiConversation:
        types = self._types
        contents = [
            types.Content(
                role="model" if h["role"] == "assistant" else "user",
                parts=[types.Part.from_text(text=h["content"])],
            )
            for h in history
        ]
        contents.append(types.Content(role="user", parts=[types.Part.from_text(text=text)]))
        return GeminiConversation(contents, self._model)

    async def step(self, conversation: GeminiConversation, seconds: float) -> ModelTurn:
        from google.auth import exceptions as auth_errors
        from google.genai import errors

        types = self._types
        config = types.GenerateContentConfig(
            system_instruction=self._instructions,
            tools=self._tools,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            # Enough reasoning to notice a missing or ambiguous value before acting.
            thinking_config=types.ThinkingConfig(thinking_level=types.ThinkingLevel.MEDIUM),
            http_options=types.HttpOptions(timeout=int(seconds * 1000)),
        )
        started = time.monotonic()
        try:
            response = await self._client.aio.models.generate_content(
                model=conversation.model, contents=conversation.contents, config=config
            )
        except errors.ClientError as exc:
            if exc.code in (401, 403):
                raise LLMUnavailableError(VERTEX_ACCESS_DENIED) from exc
            if exc.code == 429:
                raise LLMUnavailableError("quota LLM atteint") from exc
            raise LLMUnavailableError(f"erreur LLM {exc.code}") from exc
        except errors.APIError as exc:
            raise LLMUnavailableError(f"erreur LLM {exc.code}") from exc
        except auth_errors.RefreshError as exc:  # Vertex AI token refresh refused
            raise LLMUnavailableError(VERTEX_ACCESS_DENIED) from exc
        # The token refresh runs inside the request: google-auth reports its network failure
        # as TransportError, not as an HTTP client error.
        except (httpx2.HTTPError, OSError, auth_errors.TransportError) as exc:
            raise LLMUnavailableError("LLM injoignable") from exc
        log_usage("conversation", conversation.model, response, started)
        feedback = getattr(response, "prompt_feedback", None)
        if feedback is not None and feedback.block_reason:
            return ModelTurn([], refused=True)
        candidate = (response.candidates or [None])[0]
        if candidate is None:
            return ModelTurn([], refused=True)
        reason = str(getattr(candidate.finish_reason, "name", candidate.finish_reason or ""))
        if reason == "MAX_TOKENS":
            return ModelTurn([], truncated=True)
        if candidate.content is None:
            return ModelTurn([], refused=True)
        if reason in GEMINI_BLOCKED:
            return ModelTurn([], refused=True)
        conversation.contents.append(candidate.content)  # unchanged: keeps thought signatures
        parts = candidate.content.parts or []
        calls = [
            ToolCall(
                p.function_call.id or p.function_call.name,
                p.function_call.name,
                dict(p.function_call.args or {}),
            )
            for p in parts
            if p.function_call is not None and p.function_call.name
        ]
        text = "\n".join(p.text for p in parts if p.text and not p.thought).strip()
        return ModelTurn(calls, text)

    def add_results(
        self, conversation: GeminiConversation, results: list[tuple[ToolCall, dict[str, Any]]]
    ) -> None:
        types = self._types
        conversation.contents.append(
            types.Content(
                role="user",
                parts=[
                    types.Part(
                        function_response=types.FunctionResponse(
                            id=call.id if call.id != call.name else None,
                            name=call.name,
                            response=json.loads(dump_result(outcome)),
                        )
                    )
                    for call, outcome in results
                ],
            )
        )
