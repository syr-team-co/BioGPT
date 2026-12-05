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


def _memory_summary_meta_path(folder_path: str) -> str:
    base = ensure_biolab_dir(str(folder_path or "").strip())
    return os.path.join(base, DEFAULT_SUMMARY_META) if base else ""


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


def _rewrite_history_after_compaction(
    folder_path: str,
    compaction_event: dict[str, Any],
    first_kept_message_id: str | None,
    *,
    file_name: str = DEFAULT_HISTORY_JSONL,
) -> None:
    """Rewrite JSONL to: [compaction_event] + [recent message events only].

    Removes all events that were already summarised so the file stays small.
    Falls back to plain append if anything goes wrong.
    """
    path = get_history_jsonl_path(folder_path, file_name=file_name)
    needle = str(first_kept_message_id or "").strip()

    all_events = read_history_events(folder_path, file_name=file_name)

    # Find where the recent (unsummarised) messages begin.
    start_idx = 0
    if needle:
        for i, ev in enumerate(all_events):
            if ev.get("type") == "message":
                payload = ev.get("payload") or {}
                msg_id = str(payload.get("id") or "").strip()
                if msg_id == needle:
                    start_idx = i
                    break

    # Keep only message-type events from start_idx onwards.
    kept = [ev for ev in all_events[start_idx:] if ev.get("type") == "message"]
    new_events = [compaction_event] + kept

    try:
        with open(path, "w", encoding="utf-8") as f:
            for ev in new_events:
                f.write(json.dumps(ev, ensure_ascii=False) + "\n")
    except Exception:
        # Fallback: at least append the compaction record so it isn't lost.
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(compaction_event, ensure_ascii=False) + "\n")
        except Exception:
            pass


def append_compaction_event(
    folder_path: str,
    *,
    summary: str,
    first_kept_message_id: str | None,
    source_message_ids: list[str] | None = None,
    tokens_before: int | None = None,
    tokens_after: int | None = None,
    file_name: str = DEFAULT_HISTORY_JSONL,
) -> bool:
    payload = {
        "summary": str(summary or "").strip(),
        "first_kept_message_id": str(first_kept_message_id or "").strip() or None,
        "source_message_ids": [str(x) for x in (source_message_ids or []) if str(x).strip()],
        "tokens_before": int(tokens_before) if tokens_before is not None else None,
        "tokens_after": int(tokens_after) if tokens_after is not None else None,
    }
    event = {
        "type": "compaction",
        "source": "biomanager",
        "payload": payload,
    }
    # Persist latest summary + first_kept_message_id for fast load.
    write_memory_summary(
        folder_path,
        payload["summary"],
        first_kept_message_id=payload["first_kept_message_id"],
    )
    # Rewrite JSONL: [compaction_event] + [recent messages only].
    _rewrite_history_after_compaction(
        folder_path,
        event,
        payload["first_kept_message_id"],
        file_name=file_name,
    )
    return True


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


def read_latest_compaction(
    folder_path: str,
    *,
    file_name: str = DEFAULT_HISTORY_JSONL,
) -> dict[str, Any] | None:
    summary_path = memory_summary_path(folder_path)
    if summary_path and os.path.exists(summary_path):
        try:
            with open(summary_path, "r", encoding="utf-8") as fh:
                summary_text = fh.read().strip()
            if summary_text:
                ts_ms = None
                try:
                    ts_ms = int(os.path.getmtime(summary_path) * 1000)
                except Exception:
                    ts_ms = None
                # Recover first_kept_message_id from sidecar meta file.
                first_kept_message_id = None
                meta_path = _memory_summary_meta_path(folder_path)
                if meta_path and os.path.exists(meta_path):
                    try:
                        with open(meta_path, "r", encoding="utf-8") as mf:
                            meta = json.load(mf)
                        first_kept_message_id = meta.get("first_kept_message_id") or None
                    except Exception:
                        pass
                return {
                    "summary": summary_text,
                    "first_kept_message_id": first_kept_message_id,
                    "source_message_ids": [],
                    "tokens_before": None,
                    "tokens_after": None,
                    "ts_ms": ts_ms,
                }
        except Exception:
            pass

    events = read_history_events(folder_path, file_name=file_name, limit=None)
    for event in reversed(events):
        event_type = str(event.get("type") or "").strip().lower()
        if event_type != "compaction":
            continue
        payload = event.get("payload") if isinstance(event.get("payload"), dict) else {}
        summary = str(payload.get("summary") or event.get("summary") or "").strip()
        if not summary:
            continue
        first_kept_message_id = str(
            payload.get("first_kept_message_id")
            or event.get("first_kept_message_id")
            or ""
        ).strip()
        source_message_ids = payload.get("source_message_ids")
        if not isinstance(source_message_ids, list):
            source_message_ids = []
        return {
            "summary": summary,
            "first_kept_message_id": first_kept_message_id or None,
            "source_message_ids": [str(x) for x in source_message_ids if str(x).strip()],
            "tokens_before": payload.get("tokens_before"),
            "tokens_after": payload.get("tokens_after"),
            "ts_ms": event.get("ts_ms"),
        }
    return None


def hydrate_redis_with_messages(
    redis_client,
    *,
    redis_key: str,
    messages: list[dict[str, Any]],
    ttl_seconds: int,
    max_messages: int | None = None,
) -> bool:
    if redis_client is None or not redis_key:
        return False

    data = list(messages or [])
    if max_messages is not None and max_messages > 0 and len(data) > max_messages:
        data = data[-max_messages:]

    try:
        redis_client.delete(redis_key)
        for msg in data:
            redis_client.rpush(redis_key, json.dumps(msg, ensure_ascii=False))
        redis_client.expire(redis_key, max(60, int(ttl_seconds or 0)))
        return True
    except Exception:
        return False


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


def write_memory_summary(
    folder_path: str,
    summary: str,
    *,
    first_kept_message_id: str | None = None,
) -> bool:
    folder = str(folder_path or "").strip()
    if not folder:
        return False
    path = memory_summary_path(folder)
    if not path:
        return False
    try:
        ensure_biolab_dir(folder)
        with open(path, "w", encoding="utf-8") as f:
            f.write(str(summary or "").strip())
    except Exception:
        return False

    # Write sidecar meta so fast-path can recover first_kept_message_id.
    meta_path = _memory_summary_meta_path(folder)
    if meta_path:
        try:
            meta = {
                "first_kept_message_id": str(first_kept_message_id or "").strip() or None,
                "ts_ms": int(time.time() * 1000),
            }
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(meta, f, ensure_ascii=False)
        except Exception:
            pass
    return True
