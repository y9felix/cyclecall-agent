from contextlib import closing
from pathlib import Path
import sqlite3


class ConversationStore:
    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS message_conversations (
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    conversation_id TEXT NOT NULL,
                    PRIMARY KEY (chat_id, message_id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS chat_conversations (
                    chat_id INTEGER PRIMARY KEY NOT NULL,
                    conversation_id TEXT NOT NULL
                )
                """
            )

    def get_conversation_id(self, chat_id: int, message_id: int) -> str | None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT conversation_id FROM message_conversations WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
        return row[0] if row is not None else None

    def save_mapping(self, chat_id: int, message_id: int, conversation_id: str) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO message_conversations (chat_id, message_id, conversation_id)
                VALUES (?, ?, ?)
                ON CONFLICT(chat_id, message_id) DO UPDATE SET conversation_id = excluded.conversation_id
                """,
                (chat_id, message_id, conversation_id),
            )

    def get_chat_conversation_id(self, chat_id: int) -> str | None:
        with closing(sqlite3.connect(self.db_path)) as conn:
            row = conn.execute(
                "SELECT conversation_id FROM chat_conversations WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
        return row[0] if row is not None else None

    def save_chat_conversation_id(self, chat_id: int, conversation_id: str) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                """
                INSERT INTO chat_conversations (chat_id, conversation_id)
                VALUES (?, ?)
                ON CONFLICT(chat_id) DO UPDATE SET conversation_id = excluded.conversation_id
                """,
                (chat_id, conversation_id),
            )

    def clear_chat_conversation(self, chat_id: int) -> None:
        with closing(sqlite3.connect(self.db_path)) as conn, conn:
            conn.execute(
                "DELETE FROM chat_conversations WHERE chat_id = ?",
                (chat_id,),
            )
