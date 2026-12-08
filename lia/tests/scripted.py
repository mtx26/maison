"""A model that answers from a script (no Gemini), as Tempo's conversation tests do."""

from typing import Any

from lia.loop import ModelTurn, ToolCall
from lia.server import Tools


class ScriptedChat:
    """Answers ``steps`` in order; records what it was given."""

    def __init__(self, *steps: ModelTurn | Exception) -> None:
        self.steps = list(steps)
        self.opened: list[tuple[list[dict[str, str]], str]] = []
        self.results: list[list[tuple[ToolCall, dict[str, Any]]]] = []
        self.tools: Tools | None = None
        self.model = ""

    def __call__(self, _client: Any, tools: Tools, model: str) -> "ScriptedChat":
        self.tools, self.model = tools, model
        return self

    def open(self, history: list[dict[str, str]], text: str) -> Any:
        self.opened.append((list(history), text))
        return None

    async def step(self, conversation: Any, seconds: float) -> ModelTurn:
        step = self.steps.pop(0)
        if isinstance(step, Exception):
            raise step
        return step

    def add_results(
        self, conversation: Any, results: list[tuple[ToolCall, dict[str, Any]]]
    ) -> None:
        self.results.append(results)


def calls(*named: tuple[str, dict[str, Any]]) -> ModelTurn:
    return ModelTurn([ToolCall(name, name, arguments) for name, arguments in named])


def says(text: str) -> ModelTurn:
    return ModelTurn([], text)
