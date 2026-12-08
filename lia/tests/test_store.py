"""Lia's memory (decision of 08/12: one memory per person, the last 40 messages, 30 days)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from lia.store import Store, user_scope


def test_one_memory_per_person_with_the_last_40_messages(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me, other = user_scope("me"), user_scope("other")
    for n in range(45):
        store.remember(me, f"m{n}", f"r{n}")
    store.remember(other, "ailleurs", "ok")
    history = store.history(me)
    said = [m["content"] for m in history if m["role"] == "user"]
    assert said == [f"m{n}" for n in range(5, 45)]  # 40 messages, each with its answer
    assert len(history) == 80 and history[0]["role"] == "user"
    assert [m["content"] for m in store.history(other)] == ["ailleurs", "ok"]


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
    assert [m["content"] for m in store.history(me)] == ["récent", "oui"]


def test_an_earlier_history_is_imported_once(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me = user_scope("me")
    now = datetime.now(UTC)
    rows = [
        {
            "role": "user",
            "content": "Ajoute Campus",
            "created_at": (now - timedelta(days=2)).isoformat(),
        },
        {
            "role": "assistant",
            "content": "Fait.",
            "created_at": (now - timedelta(days=2)).isoformat(),
        },
    ]
    assert store.import_messages(me, rows) == 2
    assert store.import_messages(me, rows) == 0  # the same messages again: nothing added
    store.remember(me, "et demain ?", "Rien.")
    assert [m["content"] for m in store.history(me)] == [
        "Ajoute Campus",
        "Fait.",
        "et demain ?",
        "Rien.",
    ]


def test_kept_messages_are_purged_after_30_days(tmp_path: Path) -> None:
    store = Store(tmp_path / "lia.sqlite3")
    me = user_scope("me")
    store.remember(me, "bonjour", "salut")
    store.purge(datetime.now(UTC) + timedelta(days=29))
    assert len(store.history(me)) == 2
    store.purge(datetime.now(UTC) + timedelta(days=31))
    assert store.history(me) == []
