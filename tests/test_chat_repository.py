from __future__ import annotations

import importlib
from pathlib import Path

chat_repo_module = importlib.import_module("backend.repositories.chat_repository")


def _isolate_store(monkeypatch, tmp_path: Path) -> None:
    store_root = tmp_path / "aichat_store"
    monkeypatch.setattr(chat_repo_module, "_STORE_ROOT", store_root)
    monkeypatch.setattr(chat_repo_module, "_INDEX_PATH", store_root / "index.json")
    monkeypatch.setattr(chat_repo_module, "_MESSAGES_DIR", store_root / "messages")


def test_get_all_conversations_formats_rows(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)

    first_id = chat_repo_module.chat_repository.create_new_conversation("u1", "A")
    second_id = chat_repo_module.chat_repository.create_new_conversation("u1", "B")

    payload = chat_repo_module.chat_repository.get_all_conversations()

    assert payload == {
        "chatList": [
            {"id": second_id, "name": "B", "workingDir": ""},
            {"id": first_id, "name": "A", "workingDir": ""},
        ]
    }


def test_get_recent_messages_returns_chronological_order(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    chat_id = chat_repo_module.chat_repository.create_new_conversation("u1", "chat-a")
    old_id = chat_repo_module.chat_repository.store_message(chat_id, "old", "user")
    middle_id = chat_repo_module.chat_repository.store_message(chat_id, "middle", "model")
    new_id = chat_repo_module.chat_repository.store_message(chat_id, "new", "model")

    payload = chat_repo_module.chat_repository.get_recent_messages(chat_id, limit=2)

    assert [m["id"] for m in payload["messages"]] == [middle_id, new_id]
    assert [m["content"] for m in payload["messages"]] == ["middle", "new"]
    assert old_id not in [m["id"] for m in payload["messages"]]


def test_get_pictures_by_conversation_id_filters_and_reverses(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    chat_id = chat_repo_module.chat_repository.create_new_conversation("u1", "chat-a")
    chat_repo_module.chat_repository.store_message(chat_id, "csv", "model", file_path="/tmp/a.csv")
    png_id = chat_repo_module.chat_repository.store_message(chat_id, "png", "model", file_path="/tmp/b.png")
    jpg_id = chat_repo_module.chat_repository.store_message(chat_id, "jpg", "model", file_path="/tmp/c.JPG")

    payload = chat_repo_module.chat_repository.get_pictures_by_conversation_id(chat_id)

    assert payload == {
        "pictureList": [
            {"id": jpg_id, "path": "/tmp/c.JPG"},
            {"id": png_id, "path": "/tmp/b.png"},
        ]
    }


def test_get_last_csv_by_conversation_id_filters_and_reverses(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    chat_id = chat_repo_module.chat_repository.create_new_conversation("u1", "chat-a")
    old_id = chat_repo_module.chat_repository.store_message(chat_id, "xlsx", "model", file_path="/tmp/old.xlsx")
    new_id = chat_repo_module.chat_repository.store_message(chat_id, "tsv", "model", file_path="/tmp/new.tsv")
    chat_repo_module.chat_repository.store_message(chat_id, "png", "model", file_path="/tmp/skip.png")

    payload = chat_repo_module.chat_repository.get_last_csv_by_conversation_id(chat_id)

    assert payload == {
        "csvList": [
            {"id": new_id, "path": "/tmp/new.tsv"},
            {"id": old_id, "path": "/tmp/old.xlsx"},
        ]
    }


def test_create_new_conversation_persists_index(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)

    new_id = chat_repo_module.chat_repository.create_new_conversation("u1", "chat-a")

    assert new_id == 1
    assert chat_repo_module.chat_repository.get_all_conversations() == {
        "chatList": [{"id": 1, "name": "chat-a", "workingDir": ""}]
    }


def test_store_message_for_missing_conversation_returns_none(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)

    result = chat_repo_module.chat_repository.store_message(
        chat_id=10,
        message_text="x",
        sender_type="model",
    )

    assert result is None


def test_delete_conversation_removes_messages(monkeypatch, tmp_path):
    _isolate_store(monkeypatch, tmp_path)
    chat_id = chat_repo_module.chat_repository.create_new_conversation("u1", "chat-a")
    chat_repo_module.chat_repository.store_message(chat_id, "hello", "user")

    affected = chat_repo_module.chat_repository.delete_conversation(chat_id)

    assert affected == 1
    assert chat_repo_module.chat_repository.get_all_conversations() == {"chatList": []}
    assert chat_repo_module.chat_repository.get_recent_messages(chat_id) == {"messages": []}
