from contextlib import closing
from pathlib import Path
import sqlite3
from typing import Any


class ConversationStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_conversations (
                    chat_id INTEGER PRIMARY KEY NOT NULL,
                    conversation_id TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS module_states (
                    name TEXT PRIMARY KEY NOT NULL,
                    active INTEGER NOT NULL
                )
                """
            )

    def _fetchone(self, sql: str, params: tuple[Any, ...]) -> tuple[Any, ...] | None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            return conn.execute(sql, params).fetchone()

    def _execute(self, sql: str, params: tuple[Any, ...]) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(sql, params)

    def get_chat_conversation_id(self, chat_id: int) -> str | None:
        row = self._fetchone(
            "SELECT conversation_id FROM chat_conversations WHERE chat_id = ?",
            (chat_id,),
        )
        return row[0] if row is not None else None

    def save_chat_conversation_id(self, chat_id: int, conversation_id: str) -> None:
        self._execute(
            """
            INSERT INTO chat_conversations (chat_id, conversation_id)
            VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET conversation_id = excluded.conversation_id
            """,
            (chat_id, conversation_id),
        )

    def clear_chat_conversation(self, chat_id: int) -> None:
        self._execute("DELETE FROM chat_conversations WHERE chat_id = ?", (chat_id,))

    def get_module_active(self, name: str) -> bool | None:
        row = self._fetchone("SELECT active FROM module_states WHERE name = ?", (name,))
        return bool(row[0]) if row is not None else None

    def set_module_active(self, name: str, active: bool) -> None:
        self._execute(
            """
            INSERT INTO module_states (name, active)
            VALUES (?, ?)
            ON CONFLICT(name) DO UPDATE SET active = excluded.active
            """,
            (name, 1 if active else 0),
        )
