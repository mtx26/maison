"""Lia's state in SQLite (one replica, a volume): the messages of each person (one memory per
person, whatever the Assist window) and the Gemini model chosen in Home Assistant."""

import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

HISTORY_MESSAGES = 40
"""The person's last messages (each with its answer) given back to the model; the user's choice
of 08/12 (option A), like a chatbot."""
CONVERSATION_RETENTION = timedelta(days=30)
"""Messages older than this are deleted (the user's choice of 08/12)."""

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


def user_scope(user_id: str | None) -> str:
    """The key of a person's memory: one per Home Assistant user, whatever the Assist window
    (``user:`` alone without a user: voice satellites, for example)."""
    return f"user:{user_id or ''}"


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

    def history(self, scope: str) -> list[dict[str, str]]:
        """The last ``HISTORY_MESSAGES`` messages of the person, each with its answer."""
        with self._connect() as db:
            rows = db.execute(
                "SELECT role, content FROM message WHERE scope = ? "
                "ORDER BY created_at DESC, rowid DESC LIMIT ?",
                (scope, 2 * HISTORY_MESSAGES),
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

    def import_messages(self, scope: str, rows: Iterable[Mapping[str, str]]) -> int:
        """Add messages kept elsewhere (another assistant's history, at a switch) to a person's
        memory: rows ``role``, ``content``, ``created_at`` (ISO 8601 with its offset). Messages
        past the retention, or already there (same time, role and text), are skipped. Returns
        the number added."""
        oldest = datetime.now(UTC) - CONVERSATION_RETENTION
        added = 0
        with self._connect() as db:
            for row in rows:
                at = datetime.fromisoformat(row["created_at"]).astimezone(UTC)
                values = (scope, row["role"], row["content"], at.isoformat())
                known = db.execute(
                    "SELECT 1 FROM message WHERE scope = ? AND role = ? AND content = ? "
                    "AND created_at = ?",
                    values,
                ).fetchone()
                if at >= oldest and known is None:
                    db.execute(
                        "INSERT INTO message (scope, role, content, created_at) "
                        "VALUES (?, ?, ?, ?)",
                        values,
                    )
                    added += 1
        return added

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
