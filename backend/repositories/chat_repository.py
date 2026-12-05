from __future__ import annotations

import json
import os
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

_LOCK = threading.RLock()
_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_STORE_ROOT = _PROJECT_ROOT / "instance" / "aichat_store"
_INDEX_PATH = _STORE_ROOT / "index.json"
_MESSAGES_DIR = _STORE_ROOT / "messages"


def _now_iso() -> str:
    return datetime.now().isoformat()


def _ensure_store_dirs() -> None:
    _STORE_ROOT.mkdir(parents=True, exist_ok=True)
    _MESSAGES_DIR.mkdir(parents=True, exist_ok=True)


def _read_json(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _write_json_atomic(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f"{path.name}.{uuid.uuid4().hex}.tmp"
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp_path), str(path))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    rows: list[dict[str, Any]] = []
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    payload = json.loads(raw)
                except Exception:
                    continue
                if isinstance(payload, dict):
                    rows.append(payload)
    except Exception:
        return []
    return rows


def _write_jsonl_atomic(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f"{path.name}.{uuid.uuid4().hex}.tmp"
    with tmp_path.open("w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    os.replace(str(tmp_path), str(path))


def _default_index() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "generated_at": _now_iso(),
        "next_conversation_id": 1,
        "next_message_id": 1,
        "conversations": [],
    }


def _load_index() -> dict[str, Any]:
    _ensure_store_dirs()
    payload = _read_json(_INDEX_PATH, default=None)
    if not isinstance(payload, dict):
        payload = _default_index()
        _write_json_atomic(_INDEX_PATH, payload)
        return payload
    payload.setdefault("schema_version", 1)
    payload.setdefault("generated_at", _now_iso())
    payload["next_conversation_id"] = max(1, int(payload.get("next_conversation_id") or 1))
    payload["next_message_id"] = max(1, int(payload.get("next_message_id") or 1))
    if not isinstance(payload.get("conversations"), list):
        payload["conversations"] = []
    return payload


def _save_index(payload: dict[str, Any]) -> None:
    data = dict(payload or {})
    data["schema_version"] = 1
    data["generated_at"] = _now_iso()
    data["next_conversation_id"] = max(1, int(data.get("next_conversation_id") or 1))
    data["next_message_id"] = max(1, int(data.get("next_message_id") or 1))
    if not isinstance(data.get("conversations"), list):
        data["conversations"] = []
    _write_json_atomic(_INDEX_PATH, data)


def _messages_path(chat_id: int | str) -> Path:
    return _MESSAGES_DIR / f"{int(chat_id)}.jsonl"


def _read_messages(chat_id: int | str) -> list[dict[str, Any]]:
    try:
        safe_chat_id = int(chat_id)
    except Exception:
        return []
    if safe_chat_id <= 0:
        return []
    return _read_jsonl(_messages_path(safe_chat_id))


def _write_messages(chat_id: int | str, rows: list[dict[str, Any]]) -> None:
    _write_jsonl_atomic(_messages_path(int(chat_id)), rows)


def _to_chat_list(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    sorted_rows = sorted(
        rows,
        key=lambda row: (
            str(row.get("updated_at") or row.get("created_at") or ""),
            int(row.get("conversation_id") or 0),
        ),
        reverse=True,
    )
    return {
        "chatList": [
            {
                "id": row["conversation_id"],
                "name": row["conversation_name"],
                "workingDir": row.get("working_dir") or "",
            }
            for row in sorted_rows
        ]
    }


def _to_message_list(rows: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    sorted_rows = sorted(rows, key=lambda row: int(row.get("sequence") or 0))
    return {
        "messages": [
            {
                "id": row["message_id"],
                "type": row.get("type"),
                "content": row.get("text_content"),
                "code": row.get("code"),
                "language": row.get("language"),
                "codeRes": row.get("code_res"),
            }
            for row in sorted_rows
        ]
    }


def _to_file_list(rows: list[dict[str, Any]], key_name: str, allowed_extensions: tuple[str, ...], *, reverse: bool) -> dict[str, list[dict[str, Any]]]:
    items = []
    iterable = list(rows)
    if reverse:
        iterable.reverse()
    for row in iterable:
        file_path = row.get("file_content")
        if not file_path:
            continue
        if str(file_path).lower().endswith(allowed_extensions):
            items.append({"id": row.get("message_id"), "path": file_path})
    return {key_name: items}


def _find_conversation(index: dict[str, Any], chat_id: int) -> dict[str, Any] | None:
    for item in index.get("conversations") or []:
        if not isinstance(item, dict):
            continue
        if int(item.get("conversation_id") or 0) == chat_id:
            return item
    return None


class ChatRepository:
    def get_conversations_by_username(self, username: str):
        safe_username = str(username or "")
        with _LOCK:
            index = _load_index()
            rows = [
                item
                for item in (index.get("conversations") or [])
                if isinstance(item, dict) and str(item.get("username") or "") == safe_username
            ]
            return _to_chat_list(rows)

    def get_all_conversations(self):
        with _LOCK:
            index = _load_index()
            rows = [item for item in (index.get("conversations") or []) if isinstance(item, dict)]
            return _to_chat_list(rows)

    def get_messages_by_conversation_id(self, conversation_id):
        rows = [row for row in _read_messages(conversation_id) if bool(row.get("is_displayable", True))]
        return _to_message_list(rows)

    def get_pictures_by_conversation_id(self, conversation_id):
        rows = _read_messages(conversation_id)
        return _to_file_list(
            rows,
            "pictureList",
            (".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tiff", ".svg"),
            reverse=True,
        )

    def get_last_csv_by_conversation_id(self, conversation_id):
        rows = _read_messages(conversation_id)
        return _to_file_list(
            rows,
            "csvList",
            (".csv", ".tsv", ".xls", ".xlsx", ".ods"),
            reverse=True,
        )

    def get_recent_messages(self, conversation_id, limit: int = 10):
        safe_limit = int(limit) if limit else 10
        if safe_limit <= 0:
            safe_limit = 10
        rows = [row for row in _read_messages(conversation_id) if bool(row.get("is_displayable", True))]
        rows = sorted(rows, key=lambda row: int(row.get("sequence") or 0), reverse=True)[:safe_limit]
        rows.reverse()
        return _to_message_list(rows)

    def get_message_file_by_id(self, message_id):
        try:
            target_id = int(message_id)
        except Exception:
            return None
        if target_id <= 0:
            return None
        with _LOCK:
            index = _load_index()
            for conv in index.get("conversations") or []:
                if not isinstance(conv, dict):
                    continue
                chat_id = int(conv.get("conversation_id") or 0)
                for row in _read_messages(chat_id):
                    if int(row.get("message_id") or 0) == target_id:
                        return row.get("file_content")
        return None

    def create_new_conversation(self, username: str, conversation_name: str):
        with _LOCK:
            index = _load_index()
            conversation_id = int(index.get("next_conversation_id") or 1)
            index["next_conversation_id"] = conversation_id + 1
            now_iso = _now_iso()
            index.setdefault("conversations", []).append(
                {
                    "conversation_id": conversation_id,
                    "username": str(username or ""),
                    "conversation_name": str(conversation_name or "").strip() or f"Chat {conversation_id}",
                    "created_at": now_iso,
                    "updated_at": now_iso,
                }
            )
            _save_index(index)
            return conversation_id

    def get_conversation_working_dir(self, chat_id):
        try:
            safe_chat_id = int(chat_id)
        except Exception:
            return ""
        if safe_chat_id <= 0:
            return ""
        with _LOCK:
            index = _load_index()
            conversation = _find_conversation(index, safe_chat_id)
            if conversation is None:
                return ""
            return str(conversation.get("working_dir") or "").strip()

    def update_conversation_working_dir(self, chat_id, working_dir: str):
        try:
            safe_chat_id = int(chat_id)
        except Exception:
            return 0
        if safe_chat_id <= 0:
            return 0
        with _LOCK:
            index = _load_index()
            conversation = _find_conversation(index, safe_chat_id)
            if conversation is None:
                return 0
            conversation["working_dir"] = str(working_dir or "").strip()
            conversation["updated_at"] = _now_iso()
            _save_index(index)
            return 1

    def delete_conversation(self, chat_id):
        try:
            safe_chat_id = int(chat_id)
        except Exception:
            return 0
        if safe_chat_id <= 0:
            return 0
        with _LOCK:
            index = _load_index()
            rows = [item for item in (index.get("conversations") or []) if isinstance(item, dict)]
            kept = [item for item in rows if int(item.get("conversation_id") or 0) != safe_chat_id]
            if len(kept) == len(rows):
                return 0
            index["conversations"] = kept
            _save_index(index)
            msg_path = _messages_path(safe_chat_id)
            if msg_path.exists():
                msg_path.unlink()
            return 1

    def hide_messages_by_chat_id(self, chat_id):
        try:
            safe_chat_id = int(chat_id)
        except Exception:
            return 0
        if safe_chat_id <= 0:
            return 0
        with _LOCK:
            rows = _read_messages(safe_chat_id)
            affected = 0
            for row in rows:
                if bool(row.get("is_displayable", True)):
                    row["is_displayable"] = False
                    affected += 1
            if affected <= 0:
                return 0
            _write_messages(safe_chat_id, rows)
            index = _load_index()
            conversation = _find_conversation(index, safe_chat_id)
            if conversation is not None:
                conversation["updated_at"] = _now_iso()
                _save_index(index)
            return affected

    def get_max_message_order(self, chat_id):
        rows = _read_messages(chat_id)
        return max((int((row or {}).get("sequence") or 0) for row in rows), default=0)

    def store_message(
        self,
        chat_id,
        message_text,
        sender_type,
        language=None,
        code=None,
        code_res=None,
        file_path=None,
    ):
        try:
            safe_chat_id = int(chat_id)
        except Exception:
            return None
        if safe_chat_id <= 0:
            return None

        with _LOCK:
            index = _load_index()
            conversation = _find_conversation(index, safe_chat_id)
            if conversation is None:
                return None

            rows = _read_messages(safe_chat_id)
            message_id = int(index.get("next_message_id") or 1)
            index["next_message_id"] = message_id + 1
            sequence = max((int((row or {}).get("sequence") or 0) for row in rows), default=0) + 1
            row = {
                "message_id": message_id,
                "conversation_id": safe_chat_id,
                "sequence": sequence,
                "text_content": message_text,
                "is_displayable": True,
                "type": sender_type,
                "language": language,
                "code": code,
                "code_res": code_res,
                "file_content": file_path,
                "parent_message_id": None,
                "created_at": _now_iso(),
            }
            rows.append(row)
            _write_messages(safe_chat_id, rows)
            conversation["updated_at"] = _now_iso()
            _save_index(index)
            return message_id

    def store_message_zsy(self, chat_id, message_text, sender_type, parent_message_id=None):
        try:
            safe_chat_id = int(chat_id)
        except Exception:
            return None
        if safe_chat_id <= 0:
            return None

        with _LOCK:
            index = _load_index()
            conversation = _find_conversation(index, safe_chat_id)
            if conversation is None:
                return None

            rows = _read_messages(safe_chat_id)
            message_id = int(index.get("next_message_id") or 1)
            index["next_message_id"] = message_id + 1
            sequence = max((int((row or {}).get("sequence") or 0) for row in rows), default=0) + 1
            row = {
                "message_id": message_id,
                "conversation_id": safe_chat_id,
                "sequence": sequence,
                "text_content": message_text,
                "is_displayable": True,
                "type": sender_type,
                "language": None,
                "code": None,
                "code_res": None,
                "file_content": None,
                "parent_message_id": parent_message_id,
                "created_at": _now_iso(),
            }
            rows.append(row)
            _write_messages(safe_chat_id, rows)
            conversation["updated_at"] = _now_iso()
            _save_index(index)
            return message_id

    def get_file_path_by_message_id(self, message_id):
        return self.get_message_file_by_id(message_id)


chat_repository = ChatRepository()
