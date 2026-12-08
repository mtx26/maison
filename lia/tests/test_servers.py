"""Several MCP servers in one message (no network, no Gemini): the leading server's turn, the
plain tools of the others, a server out of reach."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from mcp import MCPError

from lia.app import create_app
from lia.config import Settings
from lia.loop import ToolCall
from lia.server import IDENTITY, Outcome, ServerSession, ServerUnavailableError, Tools, merge
from tests.scripted import ScriptedChat, calls, says

HA = "H" * 32


def tool(name: str) -> dict[str, Any]:
    return {"name": name, "description": name, "input_schema": {"type": "object"}}


class LeadTurn:
    name = "planner"

    def __init__(self, text: str) -> None:
        self._text = text
        self.acted: list[str] = []

    def prompt(self) -> str:
        return f"[planner] {self._text}"

    def ended(self) -> bool:
        return False

    async def act(self, call: ToolCall, calls: int) -> dict[str, Any]:
        self.acted.append(call.name)
        return {"ok": True, "by": "planner"}

    async def finish(self, text: str, said: list[str]) -> dict[str, Any]:
        block = {"element": "planner-preview", "title": "Aperçu", "text": "avant/après"}
        return {
            "reply": f"{text} (planner)",
            "changed": True,
            "status": "completed",
            "display": [block],
        }

    async def abort(self, reason: str) -> dict[str, Any]:
        return {"reply": reason, "changed": False, "status": "interrupted"}


class Lead:
    name = "planner"

    async def tools(self) -> Tools:
        return Tools("Consigne du planificateur.", [tool("plan")], frozenset(), leads=True)

    async def start(self, text: str, *rest: Any) -> LeadTurn:
        return LeadTurn(text)


class Plain:
    name = "coach"

    def __init__(self) -> None:
        self.called: list[str] = []

    async def tools(self) -> Tools:
        return Tools("Consigne du coach.", [tool("session"), tool("plan")], frozenset())

    async def call(self, name: str, arguments: dict[str, Any]) -> Outcome:
        self.called.append(name)
        block = {"element": "coach-session", "title": "Séance", "text": "Mardi 18 h"}
        return Outcome({"ok": True, "by": "coach"}, changed=True, display=[block])


def lia(tmp_path: Path, chat: ScriptedChat, sessions: dict[str, Any]) -> TestClient:
    @asynccontextmanager
    async def connect(name: str, url: str, token: str, timeout: float) -> AsyncIterator[Any]:
        if name not in sessions:
            raise ServerUnavailableError(f"{name} injoignable")
        yield sessions[name]

    names = [*sessions, "away"]
    settings = Settings(
        ha_token=HA,
        servers={name: f"http://{name}/mcp" for name in names},
        server_tokens={name: "T" * 32 for name in names},
        data_dir=tmp_path,
    )
    app = create_app(settings, gemini=object(), server=connect, chat=chat)
    return TestClient(app, headers={"Authorization": f"Bearer {HA}"})


def say(client: TestClient, text: str) -> dict[str, Any]:
    answer = client.post("/v1/conversation", json={"text": text})
    assert answer.status_code == 200, answer.text
    return dict(answer.json())


def test_the_leading_server_and_the_plain_tools_of_the_others(tmp_path: Path) -> None:
    coach = Plain()
    chat = ScriptedChat(calls(("session", {}), ("plan", {})), says("C'est fait."))
    reply = say(lia(tmp_path, chat, {"planner": Lead(), "coach": coach}), "Ajoute une séance")
    assert chat.tools is not None
    assert [t["name"] for t in chat.tools.tools] == ["plan", "session"]  # "plan" once: planner's
    assert chat.tools.instructions == (
        f"{IDENTITY}\n\n## planner\nConsigne du planificateur.\n\n## coach\nConsigne du coach.\n\n"
        "Services injoignables pour ce message : away. Dis-le si la demande en dépend."
    )
    assert chat.opened[-1][1] == "[planner] Ajoute une séance"
    assert [outcome["by"] for _, outcome in chat.results[0]] == ["coach", "planner"]
    assert coach.called == ["session"]
    assert reply["reply"] == "C'est fait. (planner)"  # the leading server writes the reply
    assert reply["servers"] == ["planner", "coach"]
    assert [(b["element"], b["server"]) for b in reply["display"]] == [
        ("planner-preview", "planner"),  # the leading server's first
        ("coach-session", "coach"),
    ]


def test_without_a_leading_server_lia_answers(tmp_path: Path) -> None:
    chat = ScriptedChat(calls(("session", {})), says("Séance notée."))
    reply = say(lia(tmp_path, chat, {"coach": Plain()}), "Ajoute une séance")
    assert chat.opened[-1][1] == "Ajoute une séance"
    assert reply == {
        "reply": "Séance notée.",
        "used_llm": True,
        "changed": True,  # the server said so (lia/changed)
        "status": "completed",
        "servers": ["coach"],
        "display": [
            {"element": "coach-session", "title": "Séance", "text": "Mardi 18 h", "server": "coach"}
        ],
    }


def test_no_server_reachable_is_503(tmp_path: Path) -> None:
    client = lia(tmp_path, ScriptedChat(says("jamais")), {})
    assert client.post("/v1/conversation", json={"text": "Salut"}).status_code == 503


def test_a_plain_server_s_error_is_read_by_the_model() -> None:
    import asyncio

    class Failing:
        name = "coach"

        async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
            raise MCPError(-1, "boom")

    session = ServerSession("coach", Failing())  # type: ignore[arg-type]
    outcome = asyncio.run(session.call("session", {}))
    assert outcome.result["ok"] is False and "coach" in outcome.result["error"]
    assert not outcome.changed and outcome.display == []


def test_one_server_s_instructions_and_tools_are_given_as_they_are() -> None:
    """One server (Tempo alone): the model reads what it serves, after Lia's identity."""
    alone = Tools("Consigne.", [tool("plan"), tool("free")], frozenset({"free"}), leads=True)
    merged = merge({"planner": alone}, [])
    assert merged == Tools(f"{IDENTITY}\n\nConsigne.", alone.tools, alone.first)


def test_a_tool_left_out_by_a_name_collision_is_not_run_first() -> None:
    planner = Tools("P.", [tool("plan")], frozenset())
    coach = Tools("C.", [tool("plan"), tool("session")], frozenset({"plan", "session"}))
    merged = merge({"planner": planner, "coach": coach}, [])
    assert [t["name"] for t in merged.tools] == ["plan", "session"]
    assert merged.first == frozenset({"session"})  # "plan" is the planner's, not run first


def test_a_server_whose_tools_cannot_be_listed_is_skipped(tmp_path: Path) -> None:
    class Unlisted(Plain):
        async def tools(self) -> Tools:
            raise MCPError(-1, "boom")

    chat = ScriptedChat(says("Je ne peux pas joindre le coach."))
    reply = say(lia(tmp_path, chat, {"planner": Lead(), "coach": Unlisted()}), "Ma séance ?")
    assert chat.tools is not None
    assert "Services injoignables pour ce message : coach, away." in chat.tools.instructions
    assert reply["servers"] == ["planner"]


def test_a_change_by_a_plain_server_is_in_the_reply(tmp_path: Path) -> None:
    """The leading server changed nothing, the coach did: the reply says something changed (Home
    Assistant then tells the integrations of the turn's servers)."""

    class Unchanged(LeadTurn):
        async def finish(self, text: str, said: list[str]) -> dict[str, Any]:
            return {"reply": text, "changed": False, "status": "completed"}

    class QuietLead(Lead):
        async def start(self, text: str, *rest: Any) -> LeadTurn:
            return Unchanged(text)

    chat = ScriptedChat(calls(("session", {})), says("Séance ajoutée."))
    reply = say(lia(tmp_path, chat, {"planner": QuietLead(), "coach": Plain()}), "Relis mes mails")
    assert reply["changed"] is True and reply["servers"] == ["planner", "coach"]
