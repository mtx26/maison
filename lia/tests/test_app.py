"""Lia's API without an MCP server or Gemini: token, settings, Gemini not configured."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from lia.app import create_app
from lia.config import Settings
from lia.server import ServerSession, Tools
from lia.store import Store, user_scope

HA = "H" * 32


class NoTurn:
    """A server's session: a turn that starts and is never driven."""

    started: ClassVar[list[tuple[Any, ...]]] = []

    async def tools(self) -> Tools:
        return Tools("", [], frozenset(), leads=True)

    async def start(self, *given: Any) -> object:
        self.started.append(given[:4])
        return object()


@asynccontextmanager
async def fake_server(
    name: str, url: str, token: str, timeout: float
) -> AsyncIterator[ServerSession]:
    yield NoTurn()  # type: ignore[misc]


def client(tmp_path: Path) -> TestClient:
    settings = Settings(
        ha_token=HA,
        servers={"planner": "http://planner/mcp"},
        server_tokens={"planner": "T" * 32},
        data_dir=tmp_path,
        vertex_project_id=None,
    )
    return TestClient(create_app(settings, server=fake_server))


def test_home_assistant_s_token_only(tmp_path: Path) -> None:
    lia = client(tmp_path)
    assert lia.get("/health").json() == {"status": "ok"}
    for headers in ({}, {"Authorization": "Bearer nope"}, {"Authorization": f"Basic {HA}"}):
        assert lia.get("/v1/llm", headers=headers).status_code == 401
        answer = lia.post("/v1/conversation", json={"text": "salut"}, headers=headers)
        assert answer.status_code == 401
        assert lia.get("/v1/history", headers=headers).status_code == 401
        assert lia.get("/v1/conversations", headers=headers).status_code == 401


def test_without_gemini_the_user_is_told_and_nothing_changes(tmp_path: Path) -> None:
    lia = client(tmp_path)
    auth = {"Authorization": f"Bearer {HA}"}
    assert lia.get("/v1/llm", headers=auth).json() == {
        "enabled": False,
        "model": None,
        "default": "gemini-3.5-flash-lite",
        "models": [],
    }
    assert lia.put("/v1/llm", json={"model": None}, headers=auth).status_code == 409
    reply = lia.post("/v1/conversation", json={"text": "salut"}, headers=auth).json()
    assert reply["error"] == "llm_unavailable" and not reply["changed"]
    assert "assistant Gemini non configuré" in reply["reply"]
    # A new conversation (none kept yet), its id the server's thread; or the one named.
    thread = NoTurn.started[-1][1]
    assert NoTurn.started[-1] == ("salut", thread, None, None) and thread.startswith("lia-")
    lia.post("/v1/conversation", json={"text": "x", "conversation_id": "lia-b"}, headers=auth)
    assert NoTurn.started[-1][1] == "lia-b"


def test_servers_each_with_its_token(tmp_path: Path) -> None:
    """At least one MCP server, each with its token."""
    with pytest.raises(ValidationError, match="at least one"):
        Settings(ha_token=HA, data_dir=tmp_path, servers={}, server_tokens={})
    with pytest.raises(ValidationError, match="secret lia_planner_token"):
        Settings(ha_token=HA, data_dir=tmp_path, servers={"planner": "http://planner/mcp"})


def test_the_conversations_of_each_person_for_the_card(tmp_path: Path) -> None:
    lia = client(tmp_path)
    auth = {"Authorization": f"Bearer {HA}"}
    store = Store(tmp_path / "lia.sqlite3")
    block = {"element": "tempo-plan-preview"}
    store.remember(user_scope("u1"), "lia-a", "bonjour", "Bonjour !")
    store.remember(user_scope("u1"), "lia-b", "ajoute un footing", "Je confirme ?", [block])
    store.remember(user_scope("u2"), "lia-c", "salut", "Salut !")
    listed = lia.get("/v1/conversations", params={"user_id": "u1"}, headers=auth).json()
    assert [(c["id"], c["title"]) for c in listed["conversations"]] == [
        ("lia-b", "ajoute un footing"),
        ("lia-a", "bonjour"),
    ]
    last = {
        "conversation_id": "lia-b",
        "messages": [
            {"role": "user", "content": "ajoute un footing", "display": []},
            {"role": "assistant", "content": "Je confirme ?", "display": [block]},
        ],
    }
    assert lia.get("/v1/history", params={"user_id": "u1"}, headers=auth).json() == last
    one = {"user_id": "u1", "conversation_id": "lia-a"}
    assert [
        m["content"] for m in lia.get("/v1/history", params=one, headers=auth).json()["messages"]
    ] == ["bonjour", "Bonjour !"]
    theirs = {"user_id": "u1", "conversation_id": "lia-c"}  # another person's: nothing
    assert lia.get("/v1/history", params=theirs, headers=auth).json()["messages"] == []
    assert lia.get("/v1/history", params={"user_id": "u3"}, headers=auth).json() == {
        "conversation_id": None,
        "messages": [],
    }
