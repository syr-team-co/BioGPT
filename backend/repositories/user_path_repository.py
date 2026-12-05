from __future__ import annotations

import json
import os
import uuid
from pathlib import Path
from typing import Any

PROJECT_ROOT = str(Path(__file__).resolve().parents[2])


def _store_path() -> str:
    root = os.path.join(PROJECT_ROOT, "instance")
    os.makedirs(root, exist_ok=True)
    return os.path.join(root, "user_paths.json")


def _read_store() -> dict[str, Any]:
    path = _store_path()
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _write_store(payload: dict[str, Any]) -> None:
    path = _store_path()
    tmp_path = f"{path}.{uuid.uuid4().hex}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    os.replace(tmp_path, path)


class UserPathRepository:
    def get_default_file_path(self, username: str):
        user_key = str(username or "").strip()
        if not user_key:
            return None
        store = _read_store()
        record = store.get(user_key)
        if isinstance(record, dict):
            value = record.get("default_file_path")
            return str(value).strip() if value else None
        return None

    def update_default_file_path(self, username: str, new_path: str):
        user_key = str(username or "").strip()
        if not user_key:
            return 0
        store = _read_store()
        store[user_key] = {"default_file_path": str(new_path or "").strip()}
        _write_store(store)
        return 1


user_path_repository = UserPathRepository()


def get_default_file_path(username: str):
    return user_path_repository.get_default_file_path(username)


def update_default_file_path(username: str, new_path: str):
    return user_path_repository.update_default_file_path(username, new_path)
