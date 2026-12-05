from __future__ import annotations

import json
import os
import re
import uuid
from pathlib import Path
from typing import Any

from backend.services.biolab.workspace.workspace_paths import tasks_dir_path

TASK_IDENTITY_VERSION = 1
_TASK_NO_RE = re.compile(r"^T(?P<number>[1-9]\d*)$")


def _identity_dir(project_path: str) -> Path:
    return Path(tasks_dir_path(project_path)) / "identity"


def _normalized_task_no(value: Any) -> str:
    text = str(value or "").strip().upper()
    match = _TASK_NO_RE.fullmatch(text)
    if not match:
        return ""
    return f"T{int(match.group('number')):03d}"


def _task_number(value: Any) -> int:
    normalized = _normalized_task_no(value)
    return int(normalized[1:]) if normalized else 0


def _legacy_task_uid(project_path: str, node_id: str) -> str:
    seed = f"{os.path.abspath(str(project_path or ''))}:{str(node_id or '').strip()}"
    return f"tsk_{uuid.uuid5(uuid.NAMESPACE_URL, seed).hex}"


def new_task_uid() -> str:
    return f"tsk_{uuid.uuid4().hex}"


def task_display_name(node: dict[str, Any]) -> str:
    task_no = _normalized_task_no(node.get("task_no"))
    title = str(
        node.get("task_title")
        or node.get("label")
        or node.get("step_name")
        or node.get("id")
        or ""
    ).strip()
    return f"{task_no} · {title}" if task_no and title else (task_no or title)


def _reservation_payload(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    return payload if isinstance(payload, dict) else {}


def _reserved_task_no(project_path: str, task_uid: str) -> str:
    root = _identity_dir(project_path)
    if not root.is_dir():
        return ""
    for path in root.glob("T*.json"):
        payload = _reservation_payload(path)
        if str(payload.get("task_uid") or "").strip() == task_uid:
            return _normalized_task_no(payload.get("task_no") or path.stem)
    return ""


def _reserve_task_no(
    project_path: str,
    task_uid: str,
    *,
    preferred: str = "",
    minimum: int = 1,
) -> str:
    existing = _reserved_task_no(project_path, task_uid)
    if existing:
        return existing
    root = _identity_dir(project_path)
    root.mkdir(parents=True, exist_ok=True)
    preferred_no = _normalized_task_no(preferred)
    candidate = max(1, int(minimum or 1))
    if preferred_no:
        candidate = _task_number(preferred_no)
    while True:
        task_no = f"T{candidate:03d}"
        path = root / f"{task_no}.json"
        payload = {
            "schema_version": TASK_IDENTITY_VERSION,
            "task_uid": task_uid,
            "task_no": task_no,
        }
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            current = _reservation_payload(path)
            if str(current.get("task_uid") or "").strip() == task_uid:
                return task_no
            candidate += 1
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=2)
            fh.flush()
            os.fsync(fh.fileno())
        return task_no


def ensure_node_task_identity(
    node: dict[str, Any],
    *,
    project_path: str,
    minimum_task_number: int = 1,
    new_task: bool = False,
) -> bool:
    if not isinstance(node, dict):
        return False
    changed = False
    node_id = str(node.get("id") or "").strip()
    task_uid = str(node.get("task_uid") or "").strip()
    if not task_uid:
        task_uid = new_task_uid() if new_task else _legacy_task_uid(project_path, node_id)
        node["task_uid"] = task_uid
        changed = True
    task_no = _reserve_task_no(
        project_path,
        task_uid,
        preferred=str(node.get("task_no") or ""),
        minimum=minimum_task_number,
    )
    if node.get("task_no") != task_no:
        node["task_no"] = task_no
        changed = True
    title = str(
        node.get("task_title")
        or node.get("label")
        or node.get("step_name")
        or node_id
        or task_no
    ).strip()
    if node.get("task_title") != title:
        node["task_title"] = title
        changed = True
    if int(node.get("task_identity_version") or 0) != TASK_IDENTITY_VERSION:
        node["task_identity_version"] = TASK_IDENTITY_VERSION
        changed = True
    return changed


def ensure_plan_task_identities(
    plan: dict[str, Any],
    *,
    project_path: str,
) -> bool:
    nodes = plan.get("nodes") if isinstance(plan.get("nodes"), list) else []
    changed = False
    next_number = 1
    for node in nodes:
        if not isinstance(node, dict):
            continue
        changed = ensure_node_task_identity(
            node,
            project_path=project_path,
            minimum_task_number=next_number,
        ) or changed
        next_number = max(next_number, _task_number(node.get("task_no")) + 1)
        if str(node.get("output_dir") or "").strip():
            continue
        outputs = [
            str(item or "").strip().replace("\\", "/")
            for item in (node.get("outputs") or [])
            if str(item or "").strip()
        ]
        output_parent = ""
        if outputs and outputs[0].startswith("outputs/"):
            parts = outputs[0].split("/")
            if len(parts) >= 3:
                output_parent = "/".join(parts[:2])
        status = str(node.get("status") or "").strip().lower()
        if output_parent:
            node["output_dir"] = output_parent
            changed = True
        elif status not in {"success", "done", "completed", "succeeded"}:
            node["output_dir"] = f"outputs/{node['task_no']}"
            changed = True
    return changed
