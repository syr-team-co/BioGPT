import json
import os
from collections import Counter
from pathlib import Path
from typing import Any


def _safe_json_loads(value: Any) -> Any:
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            return json.loads(raw)
        except Exception:
            return None
    return None


def _collect_directory_rel_files(directory_path: str, sample_limit: int = 20) -> tuple[list[str], list[str]]:
    files: list[str] = []
    samples: list[str] = []
    root_path = Path(directory_path)
    for root, _dirs, names in os.walk(directory_path):
        for name in names:
            abs_path = Path(root) / name
            try:
                rel = abs_path.relative_to(root_path).as_posix()
            except Exception:
                rel = name
            files.append(rel)
            if len(samples) < sample_limit:
                samples.append(rel)
    files.sort()
    return files, samples


def _extract_directory_entries_from_payload(payload_json: Any) -> list[dict]:
    payload_obj = _safe_json_loads(payload_json)
    if not isinstance(payload_obj, dict):
        return []
    meta = payload_obj.get("meta") if isinstance(payload_obj.get("meta"), dict) else {}
    parser = str(meta.get("parser", "")).lower()
    if parser != "directory":
        return []

    data_text = payload_obj.get("dataText")
    parsed_entries = _safe_json_loads(data_text)
    if not isinstance(parsed_entries, list):
        return []
    return [item for item in parsed_entries if isinstance(item, dict)]


def is_directory_meta_stale(directory_path: str, payload_json: Any) -> bool:
    if not os.path.isdir(directory_path):
        return False

    current_rel_files, _ = _collect_directory_rel_files(directory_path, sample_limit=0)
    current_names = Counter(Path(p).name for p in current_rel_files)

    entries = _extract_directory_entries_from_payload(payload_json)
    if not entries:
        return True

    historic_names = Counter(str(item.get("file_name", "")).strip() for item in entries if str(item.get("file_name", "")).strip())
    if not historic_names:
        return True

    return current_names != historic_names


def build_directory_live_snapshot_text(directory_path: str, sample_limit: int = 20) -> str:
    rel_files, samples = _collect_directory_rel_files(directory_path, sample_limit=sample_limit)
    ext_counter: dict[str, int] = {}
    for rel in rel_files:
        ext = Path(rel).suffix.lower() or "<no_ext>"
        ext_counter[ext] = ext_counter.get(ext, 0) + 1

    ext_line = ", ".join(
        f"{ext}={count}" for ext, count in sorted(ext_counter.items(), key=lambda kv: (-kv[1], kv[0]))
    ) or "unknown"
    sample_line = ", ".join(samples) if samples else "none"
    return "\n".join(
        [
            f"path: {directory_path}",
            "type: directory",
            f"total_files: {len(rel_files)}",
            f"extensions: {ext_line}",
            f"sample_files: {sample_line}",
        ]
    )


def get_directory_tree_latest_mtime(directory_path: str) -> float:
    latest = 0.0
    try:
        latest = max(latest, os.path.getmtime(directory_path))
    except Exception:
        return 0.0

    for root, dirs, files in os.walk(directory_path):
        for name in dirs:
            path = os.path.join(root, name)
            try:
                latest = max(latest, os.path.getmtime(path))
            except Exception:
                pass
        for name in files:
            path = os.path.join(root, name)
            try:
                latest = max(latest, os.path.getmtime(path))
            except Exception:
                pass
    return latest
