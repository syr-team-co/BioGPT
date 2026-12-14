"""Local, display-only collection labels for existing workspace project roots."""
from __future__ import annotations

import json
from pathlib import Path


CONFIG_FILE = Path(__file__).resolve().parents[3] / "instance" / "project_collections.json"


def _labels() -> dict[str, str]:
    # Read once per root listing, never per project or from project-controlled files.
    try:
        config = json.loads(CONFIG_FILE.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    groups = config.get("collections") if isinstance(config, dict) else None
    if not isinstance(groups, dict):
        return {}
    labels = {}
    for group, names in groups.items():
        if not group.strip() or not isinstance(names, list):
            return {}
        for name in names:
            if not isinstance(name, str) or not name or labels.get(name, group) != group:
                return {}
            labels[name] = group
    return labels


def with_project_collections(rows: list[dict], files_root: str | Path) -> list[dict]:
    labels = _labels()
    if not labels:
        return rows
    root = Path(files_root)
    # Studio also lists registered projects outside files/ and nested projects.
    # Only annotate direct child directories. Never mutate cached Studio records.
    return [
        {**row, "collection": labels[row["name"]]}
        if row["name"] in labels and not row.get("isFile") and Path(row["path"]).parent == root
        else row
        for row in rows
    ]
