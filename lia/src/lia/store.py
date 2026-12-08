"""Lia's state in SQLite (one replica, a volume): the recent messages of each conversation thread
and the Gemini model chosen in Home Assistant."""

import hashlib
import json
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

HISTORY_TURNS = 12
HISTORY_WINDOW = timedelta(hours=24)
"""Recent messages within one user's Assist conversation, given back to the model."""
CONVERSATION_RETENTION = timedelta(days=7)
"""Messages older than this are deleted."""

SCHEMA = """
CREATE TABLE IF NOT EXISTS message (
    scope TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS message_scope ON message (scope, created_at);
CREATE TABLE IF NOT EXISTS setting (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def thread_scope(user_id: str, conversation_id: str) -> str:
    """A stable, unambiguous key of a conversation thread."""
    return "scope:" + hashlib.sha256(json.dumps([user_id, conversation_id]).encode()).hexdigest()


class Store:
    def __init__(self, path: Path) -> None:
        self._path = path
        with self._connect() as db:
            db.executescript(SCHEMA)
        self.purge(datetime.now(UTC))

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """A connection, committed at the end (rolled back on an error) and closed."""
        with closing(sqlite3.connect(self._path)) as db, db:
            yield db

    def history(self, scope: str, now: datetime) -> list[dict[str, str]]:
        with self._connect() as db:
            rows = db.execute(
                "SELECT role, content FROM message WHERE scope = ? AND created_at >= ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (scope, (now - HISTORY_WINDOW).isoformat(), HISTORY_TURNS),
            ).fetchall()
        turns = [{"role": role, "content": content} for role, content in reversed(rows)]
        while turns and turns[0]["role"] != "user":
            turns.pop(0)  # the model's API requires the first message to be the user's
        return turns

    def remember(self, scope: str, said: str, answered: str) -> None:
        """The user's message and the answer; messages past their retention are deleted."""
        now = datetime.now(UTC)
        with self._connect() as db:
            db.executemany(
                "INSERT INTO message (scope, role, content, created_at) VALUES (?, ?, ?, ?)",
                [
                    (scope, "user", said, now.isoformat()),
                    (scope, "assistant", answered, now.isoformat()),
                ],
            )

        self.purge(now)

    def purge(self, now: datetime) -> None:
        """Delete the messages past their retention (at start and with each message)."""
        with self._connect() as db:
            db.execute(
                "DELETE FROM message WHERE created_at < ?",
                ((now - CONVERSATION_RETENTION).isoformat(),),
            )

    def model(self) -> str | None:
        with self._connect() as db:
            row = db.execute("SELECT value FROM setting WHERE key = 'llm_model'").fetchone()
        return None if row is None else str(row[0])

    def choose_model(self, model: str | None) -> None:
        with self._connect() as db:
            if model is None:
                db.execute("DELETE FROM setting WHERE key = 'llm_model'")
            else:
                db.execute(
                    "INSERT INTO setting (key, value) VALUES ('llm_model', ?) "
                    "ON CONFLICT (key) DO UPDATE SET value = excluded.value",
                    (model,),
                )
