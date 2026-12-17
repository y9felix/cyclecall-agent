import sqlite3
from pathlib import Path

from cyclecall_agent.store import ConversationStore


def test_save_and_get_round_trip(tmp_path: Path):
    db_path = tmp_path / "nested" / "dir" / "state.db"
    store = ConversationStore(db_path)

    store.save_mapping(100, 1, "conv-abc")
    assert store.get_conversation_id(100, 1) == "conv-abc"

    reloaded = ConversationStore(db_path)
    assert reloaded.get_conversation_id(100, 1) == "conv-abc"


def test_missing_mapping_returns_none(tmp_path: Path):
    store = ConversationStore(tmp_path / "state.db")
    store.save_mapping(100, 1, "conv-abc")

    assert store.get_conversation_id(100, 2) is None
    assert store.get_conversation_id(200, 1) is None


def test_save_mapping_overwrites_existing(tmp_path: Path):
    store = ConversationStore(tmp_path / "state.db")
    store.save_mapping(100, 1, "conv-old")
    store.save_mapping(100, 1, "conv-new")

    assert store.get_conversation_id(100, 1) == "conv-new"


def test_schema_matches_expected_table(tmp_path: Path):
    db_path = tmp_path / "state.db"
    ConversationStore(db_path)

    with sqlite3.connect(db_path) as conn:
        columns = conn.execute("PRAGMA table_info(message_conversations)").fetchall()

    assert [(col[1], col[2], col[3], col[5]) for col in columns] == [
        ("chat_id", "INTEGER", 1, 1),
        ("message_id", "INTEGER", 1, 2),
        ("conversation_id", "TEXT", 1, 0),
    ]
