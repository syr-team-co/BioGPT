from __future__ import annotations

import json
import os
import time
from typing import Any

from backend.services.biolab.workspace.workspace_paths import (
    chat_history_path,
    ensure_biolab_dir,
    legacy_chat_paths,
    memory_summary_path,
)

DEFAULT_HISTORY_JSONL = "chat_history.jsonl"
DEFAULT_SUMMARY_META = "memory_summary_meta.json"


def get_history_jsonl_path(folder_path: str, *, file_name: str = DEFAULT_HISTORY_JSONL) -> str:
    if file_name != DEFAULT_HISTORY_JSONL:
        return os.path.join(str(folder_path or "").strip(), file_name)
    return chat_history_path(folder_path)


def append_history_event(
    folder_path: str,
    event_obj: dict[str, Any],
    *,
    file_name: str = DEFAULT_HISTORY_JSONL,
) -> bool:
    folder = str(folder_path or "").strip()
    if not folder:
        return False

    try:
        ensure_biolab_dir(folder)
    except Exception:
        return False

    row = dict(event_obj or {})
    row.setdefault("ts_ms", int(time.time() * 1000))
    path = get_history_jsonl_path(folder, file_name=file_name)

    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False


def append_history_message(
    folder_path: str,
    message_obj: dict[str, Any],
    *,
    source: str = "unknown",
    file_name: str = DEFAULT_HISTORY_JSONL,
) -> bool:
    payload = dict(message_obj or {})
    event = {
        "type": "message",
        "source": source,
        "message_id": payload.get("id"),
        "payload": payload,
    }
    return append_history_event(folder_path, event, file_name=file_name)


def read_history_events(
    folder_path: str,
    *,
    file_name: str = DEFAULT_HISTORY_JSONL,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    path = get_history_jsonl_path(folder_path, file_name=file_name)
    if not os.path.exists(path):
        # Fallback to legacy history files in project root.
        for legacy_path in legacy_chat_paths(folder_path):
            if not os.path.exists(legacy_path):
                continue
            try:
                if legacy_path.endswith(".json"):
                    with open(legacy_path, "r", encoding="utf-8") as f:
                        rows = json.load(f)
                    if isinstance(rows, list):
                        return [r for r in rows if isinstance(r, dict)]
                    return []
                with open(legacy_path, "r", encoding="utf-8") as f:
                    lines = f.readlines()
                events: list[dict[str, Any]] = []
                for line in lines:
                    raw = line.strip()
                    if not raw:
                        continue
                    try:
                        row = json.loads(raw)
                    except Exception:
                        continue
                    if isinstance(row, dict):
                        events.append(row)
                return events
            except Exception:
                return []
        return []

    events: list[dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                raw = line.strip()
                if not raw:
                    continue
                try:
                    row = json.loads(raw)
                except Exception:
                    continue
                if isinstance(row, dict):
                    events.append(row)
    except Exception:
        return []

    if limit is not None and limit > 0 and len(events) > limit:
        return events[-limit:]
    return events


def _event_to_message(event_obj: dict[str, Any]) -> dict[str, Any] | None:
    event_type = str(event_obj.get("type") or "").strip().lower()
    if event_type == "message":
        payload = event_obj.get("payload")
        if isinstance(payload, dict):
            return payload
        return None

    # Backward compatibility for older direct-message rows.
    if "role" in event_obj and "content" in event_obj:
        return event_obj
    return None


def read_history_messages(
    folder_path: str,
    *,
    file_name: str = DEFAULT_HISTORY_JSONL,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    events = read_history_events(folder_path, file_name=file_name, limit=None)
    messages: list[dict[str, Any]] = []
    for event in events:
        msg = _event_to_message(event)
        if isinstance(msg, dict):
            messages.append(msg)

    if limit is not None and limit > 0 and len(messages) > limit:
        return messages[-limit:]
    return messages


def clear_history_archive(
    folder_path: str,
    *,
    file_name: str = DEFAULT_HISTORY_JSONL,
) -> None:
    path = get_history_jsonl_path(folder_path, file_name=file_name)
    try:
        if os.path.exists(path):
            os.remove(path)
    except Exception:
        return
    # Also clear legacy history files in project root.
    for legacy_path in legacy_chat_paths(folder_path):
        try:
            if os.path.exists(legacy_path):
                os.remove(legacy_path)
        except Exception:
            continue

