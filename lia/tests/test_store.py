"""Lia's conversations (decisions of 08/12: several per person like a chatbot, the last 40
messages of the conversation given to the model, 30 days)."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from lia.store import Store, user_scope


def test_the_model_gets_the_last_40_messages_of_its_conversation(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me, other = user_scope("me"), user_scope("other")
    for n in range(45):
        store.remember(me, "lia-a", f"m{n}", f"r{n}")
    store.remember(me, "lia-b", "ailleurs", "ok")
    store.remember(other, "lia-a", "quelqu'un d'autre", "ok")
    history = store.history(me, "lia-a")
    said = [m["content"] for m in history if m["role"] == "user"]
    assert said == [f"m{n}" for n in range(5, 45)]  # 40 messages, each with its answer
    assert len(history) == 80 and history[0]["role"] == "user"
    assert [m["content"] for m in store.history(me, "lia-b")] == ["ailleurs", "ok"]
    assert [m["content"] for m in store.history(other, "lia-a")] == ["quelqu'un d'autre", "ok"]
    assert len(store.messages(me, "lia-a")) == 90  # the card shows every message


def test_conversations_are_listed_last_used_first_named_after_their_first_message(
    tmp_path: Path,
) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me = user_scope("me")
    assert store.latest(me) is None and store.conversations(me) == []
    store.remember(me, "lia-a", "ajoute   un footing\\ndemain", "Je confirme ?")
    store.remember(me, "lia-b", "x" * 80, "ok")
    store.remember(me, "lia-a", "oui", "C'est fait.")
    listed = store.conversations(me)
    assert [(c["id"], c["title"]) for c in listed] == [
        ("lia-a", "ajoute un footing\\ndemain"),
        ("lia-b", "x" * 59 + "…"),
    ]
    assert store.latest(me) == "lia-a"
    assert store.conversations(user_scope("other")) == []


def test_a_reply_keeps_the_blocks_the_services_showed(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me = user_scope("me")
    block = {"element": "tempo-plan-preview", "actions": [{"label": "Accepter", "say": "oui"}]}
    store.remember(me, "lia-a", "ajoute", "Aperçu.", [block])
    assert store.messages(me, "lia-a") == [
        {"role": "user", "content": "ajoute", "display": []},
        {"role": "assistant", "content": "Aperçu.", "display": [block]},
    ]
    assert store.history(me, "lia-a") == [
        {"role": "user", "content": "ajoute"},
        {"role": "assistant", "content": "Aperçu."},
    ]


def test_the_single_memory_kept_before_becomes_a_first_conversation(tmp_path: Path) -> None:
    path = tmp_path / "lia.sqlite3"
    now = datetime.now(UTC).isoformat()
    with sqlite3.connect(path) as db:  # the store before conversations
        db.executescript(
            "CREATE TABLE message (scope TEXT NOT NULL, role TEXT NOT NULL, "
            "content TEXT NOT NULL, created_at TEXT NOT NULL);"
            "CREATE INDEX message_scope ON message (scope, created_at);"
        )
        db.executemany(
            "INSERT INTO message VALUES (?, ?, ?, ?)",
            [
                ("user:me", "user", "bonjour", now),
                ("user:me", "assistant", "salut", now),
                ("user:other", "user", "hello", now),
            ],
        )
    db.close()
    store = Store(path)
    [mine] = store.conversations(user_scope("me"))
    [theirs] = store.conversations(user_scope("other"))
    assert mine["title"] == "bonjour" and mine["id"].startswith("lia-")
    assert theirs["id"] != mine["id"]
    assert [m["content"] for m in store.history(user_scope("me"), mine["id"])] == [
        "bonjour",
        "salut",
    ]
    assert Store(path).conversations(user_scope("me")) == [mine]  # migrated once
    with sqlite3.connect(path) as db:  # written by Lia 0.1.1 after a rollback
        db.execute(
            "INSERT INTO message (scope, role, content, created_at) VALUES (?, ?, ?, ?)",
            ("user:me", "user", "après le retour", now),
        )
    db.close()
    listed = Store(path).conversations(user_scope("me"))
    assert len(listed) == 2 and all(c["id"].startswith("lia-") for c in listed)


def test_messages_are_forgotten_after_30_days(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me = user_scope("me")
    now = datetime.now(UTC)
    rows = [
        {"role": "user", "content": "vieux", "created_at": (now - timedelta(days=31)).isoformat()},
        {"role": "user", "content": "récent", "created_at": (now - timedelta(days=29)).isoformat()},
        {
            "role": "assistant",
            "content": "oui",
            "created_at": (now - timedelta(days=29)).isoformat(),
        },
    ]
    assert store.import_messages(me, rows) == 2
    conversation = store.latest(me)
    assert conversation is not None
    assert [m["content"] for m in store.history(me, conversation)] == ["récent", "oui"]


def test_an_earlier_history_is_imported_once_into_the_last_conversation(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me = user_scope("me")
    store.remember(me, "lia-a", "et demain ?", "Rien.")
    earlier = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    rows = [
        {"role": "user", "content": "Ajoute Campus", "created_at": earlier},
        {"role": "assistant", "content": "Fait.", "created_at": earlier},
    ]
    assert store.import_messages(me, rows) == 2
    assert store.import_messages(me, rows) == 0  # the same messages again: nothing added
    assert [m["content"] for m in store.history(me, "lia-a")] == [
        "Ajoute Campus",
        "Fait.",
        "et demain ?",
        "Rien.",
    ]


def test_kept_messages_are_purged_after_30_days(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me = user_scope("me")
    store.remember(me, "lia-a", "bonjour", "salut")
    store.purge(datetime.now(UTC) + timedelta(days=29))
    assert len(store.history(me, "lia-a")) == 2
    store.purge(datetime.now(UTC) + timedelta(days=31))
    assert store.history(me, "lia-a") == [] and store.conversations(me) == []
