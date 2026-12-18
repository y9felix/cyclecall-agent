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


def test_chat_conversation_round_trip_overwrite_and_clear(tmp_path: Path):
    db_path = tmp_path / "state.db"
    store = ConversationStore(db_path)

    assert store.get_chat_conversation_id(-100123) is None

    store.save_chat_conversation_id(-100123, "conv-1")
    assert store.get_chat_conversation_id(-100123) == "conv-1"

    store.save_chat_conversation_id(-100123, "conv-2")
    reloaded = ConversationStore(db_path)
    assert reloaded.get_chat_conversation_id(-100123) == "conv-2"

    reloaded.clear_chat_conversation(-100123)
    assert reloaded.get_chat_conversation_id(-100123) is None
    reloaded.clear_chat_conversation(-100999)


def test_chat_conversations_schema(tmp_path: Path):
    db_path = tmp_path / "state.db"
    ConversationStore(db_path)

    with sqlite3.connect(db_path) as conn:
        columns = conn.execute("PRAGMA table_info(chat_conversations)").fetchall()

    assert [(col[1], col[2], col[3], col[5]) for col in columns] == [
        ("chat_id", "INTEGER", 1, 1),
        ("conversation_id", "TEXT", 1, 0),
    ]


def test_module_states_round_trip(tmp_path: Path):
    db_path = tmp_path / "state.db"
    store = ConversationStore(db_path)

    assert store.get_module_active("ping") is None
    assert store.list_module_states() == {}

    store.set_module_active("ping", True)
    store.set_module_active("watcher", False)
    assert store.get_module_active("ping") is True
    assert store.get_module_active("watcher") is False
    assert store.list_module_states() == {"ping": True, "watcher": False}

    store.set_module_active("ping", False)
    reloaded = ConversationStore(db_path)
    assert reloaded.get_module_active("ping") is False
