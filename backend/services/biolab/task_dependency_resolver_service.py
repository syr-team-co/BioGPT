from __future__ import annotations

import hashlib
import posixpath
import re
from copy import deepcopy
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json

_ACTION_ID_RE = re.compile(r"^act_[A-Za-z0-9_-]{4,160}$")
_ACTION_OUTPUT_RE = re.compile(r"^outputs/(?P<action_id>act_[A-Za-z0-9_-]{4,160})(?:/|$)")
_OUTPUT_PLACEHOLDERS = (
    "<action_id>",
    "{action_id}",
    "${action_id}",
    "$ACTION_ID",
)
_OUTPUT_DIR_PLACEHOLDERS = (
    "<output_dir>",
    "{output_dir}",
    "${output_dir}",
)
_STANDARD_OUTPUT_DIRECTORIES = {"plots", "tables", "scripts", "objects"}
_SUCCESS_STATUSES = {"success", "succeeded", "completed", "complete", "done"}
_ROOT_SCOPE: ContextVar = ContextVar("task_registered_roots", default=None)


def _project_id_for_path(project_path: str) -> str:
    root = Path(str(project_path or "").strip()).expanduser().resolve()
    normalized = str(root).replace("\\", "/").rstrip("/").lower()
    return f"prj_{hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]}"


def artifact_id_for_path(project_path: str, relative_path: str) -> str:
    normalized_path = str(relative_path or "").replace("\\", "/").strip()
    return "art_" + hashlib.sha256(
        f"{_project_id_for_path(project_path)}|{normalized_path}".encode("utf-8")
    ).hexdigest()[:20]


def canonical_project_output_path(
    value: Any,
    *,
    project_path: str,
    action_id: str = "",
    output_dir: str = "",
    allow_action_basename: bool = False,
) -> str | None:
    """Return one canonical project-relative outputs/ path, if value names one."""

    if isinstance(value, dict):
        value = value.get("path") or value.get("relative_path") or value.get("uri")
    text = str(value or "").strip().strip("`").strip()
    if not text or text.startswith("artifact://"):
        return None
    text = text.replace("\\", "/")
    clean_action_id = str(action_id or "").strip()
    clean_output_dir = str(output_dir or "").strip().replace("\\", "/").strip("/")
    if clean_action_id:
        for placeholder in _OUTPUT_PLACEHOLDERS:
            text = text.replace(placeholder, clean_action_id)
    if clean_output_dir:
        for placeholder in _OUTPUT_DIR_PLACEHOLDERS:
            text = text.replace(placeholder, clean_output_dir)

    project_root = str(Path(project_path).expanduser().resolve()).replace("\\", "/").rstrip("/")
    lowered = text.lower()
    for prefix in (
        "/workspace/project_data/",
        f"{project_root}/",
    ):
        if lowered.startswith(prefix.lower()):
            text = text[len(prefix):]
            lowered = text.lower()
            break

    text = text.lstrip("/")
    if not text.startswith("outputs/"):
        from backend.services.files.task_bundle_service import states, safe_path
        scope = _ROOT_SCOPE.get()
        registered_states = scope[1] if scope and scope[0] == project_path else states(project_path)
        for registered in registered_states:
            registered_root = registered.get("root_dir", "")
            if not registered.get("deleted") and (text == registered_root or text.startswith(registered_root + "/")):
                try:
                    safe_path(project_path, text)
                    return text
                except ValueError:
                    return None
    if not text.startswith("outputs/"):
        first_part = text.split("/", 1)[0].lower()
        if clean_output_dir and first_part in _STANDARD_OUTPUT_DIRECTORIES:
            text = f"{clean_output_dir}/{text}"
        elif clean_output_dir and text == "report.md":
            text = f"{clean_output_dir}/{text}"
        elif (
            allow_action_basename
            and clean_output_dir
            and "/" not in text
            and not any(char.isspace() for char in text)
            and re.fullmatch(r"[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,12}", text)
        ):
            text = f"{clean_output_dir}/{text}"
        if not text.startswith("outputs/"):
            if (
                allow_action_basename
                and clean_action_id
                and "/" not in text
                and not any(char.isspace() for char in text)
                and re.fullmatch(r"[A-Za-z0-9_.-]+\.[A-Za-z0-9]{1,12}", text)
            ):
                text = f"outputs/{clean_action_id}/{text}"
            else:
                return None
    if any(char in text for char in ("*", "?", "[", "]", "\x00")):
        return None
    normalized = posixpath.normpath(text)
    if normalized == "outputs" or not normalized.startswith("outputs/"):
        return None
    if normalized.startswith("../") or "/../" in f"/{normalized}/":
        return None
    return normalized


def build_output_refs(
    project_path: str,
    *,
    action_id: str,
    output_dir: str = "",
    paths: list[Any] | tuple[Any, ...] | None,
    availability: str,
    allow_action_basename: bool = False,
    execution_run_id: str = "",
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in list(paths or [])[:100]:
        path = canonical_project_output_path(
            raw,
            project_path=project_path,
            action_id=action_id,
            output_dir=output_dir,
            allow_action_basename=allow_action_basename,
        )
        if not path or path in seen:
            continue
        seen.add(path)
        rows.append(
            {
                "artifact_id": (
                    "art_" + hashlib.sha256(
                        f"{action_id}|{execution_run_id}|{posixpath.relpath(path, output_dir)}".encode()
                    ).hexdigest()[:20]
                    if execution_run_id else artifact_id_for_path(project_path, path)
                ),
                "path": path,
                "producer_action_id": str(action_id or "").strip(),
                **({"producer_execution_run_id": execution_run_id} if execution_run_id else {}),
                "availability": str(availability or "planned").strip().lower(),
            }
        )
    return rows


def _plan_nodes(project_path: str) -> list[dict[str, Any]]:
    try:
        plan = load_plan_json(project_path)
    except Exception:
        plan = None
    return [
        dict(item)
        for item in list((plan or {}).get("nodes") or [])
        if isinstance(item, dict)
    ]


def _observer_state(project_path: str) -> dict[str, Any]:
    try:
        from backend.services.observer.observer_engine import observer_engine

        state = observer_engine.state(project_path)
    except Exception:
        state = {}
    return dict(state) if isinstance(state, dict) else {}


def _artifact_producer_index(
    project_path: str,
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]], dict[str, str]]:
    from backend.services.files.task_bundle_service import states
    registered = states(project_path)
    token = _ROOT_SCOPE.set((project_path, registered))
    try:
        return _build_artifact_producer_index(project_path, registered)
    finally:
        _ROOT_SCOPE.reset(token)


def _build_artifact_producer_index(project_path: str, registered: list[dict]):
    state = _observer_state(project_path)
    by_path: dict[str, dict[str, Any]] = {}
    by_id: dict[str, dict[str, Any]] = {}
    task_statuses: dict[str, str] = {}

    raw_index = state.get("artifact_producer_index")
    if isinstance(raw_index, dict):
        for raw_path, raw_entry in raw_index.items():
            if not isinstance(raw_entry, dict):
                continue
            path = canonical_project_output_path(
                raw_path,
                project_path=project_path,
            )
            if not path:
                continue
            entry = dict(raw_entry)
            entry["path"] = path
            by_path[path] = entry
            artifact_id = str(entry.get("artifact_id") or "").strip()
            if artifact_id:
                by_id[artifact_id] = entry

    for raw_artifact in (state.get("artifacts") or {}).values():
        if not isinstance(raw_artifact, dict):
            continue
        path = canonical_project_output_path(
            raw_artifact.get("path"),
            project_path=project_path,
        )
        if not path:
            continue
        entry = dict(raw_artifact)
        entry["path"] = path
        entry.setdefault(
            "producer_action_id",
            str(entry.get("task_id") or "").strip() or None,
        )
        by_path.setdefault(path, entry)
        artifact_id = str(entry.get("artifact_id") or "").strip()
        if artifact_id:
            by_id.setdefault(artifact_id, entry)

    for task_id, raw_task in (state.get("tasks") or {}).items():
        if isinstance(raw_task, dict):
            task_statuses[str(task_id)] = str(raw_task.get("status") or "").strip().lower()

    # Compatibility bootstrap for projects created before the Observer output index.
    for node in _plan_nodes(project_path):
        task_id = str(node.get("action_id") or node.get("id") or "").strip()
        if not task_id:
            continue
        task_statuses.setdefault(task_id, str(node.get("status") or "").strip().lower())
        output_values = list(node.get("outputs") or [])
        if not output_values:
            output_values = list(node.get("expected_outputs") or [])
        for ref in build_output_refs(
            project_path,
            action_id=task_id,
            output_dir=str(node.get("output_dir") or "").strip(),
            paths=output_values,
            availability=(
                "available"
                if task_statuses.get(task_id) in _SUCCESS_STATUSES
                else "planned"
            ),
            allow_action_basename=True,
        ):
            path = str(ref.get("path") or "")
            if path:
                by_path.setdefault(path, ref)
                by_id.setdefault(str(ref.get("artifact_id") or ""), ref)
    from backend.services.files.task_bundle_service import artifact_refs
    deleted_ids = {row["action_id"] for row in registered if row.get("deleted")}
    by_path = {k: v for k, v in by_path.items() if v.get("producer_action_id") not in deleted_ids}
    by_id = {k: v for k, v in by_id.items() if v.get("producer_action_id") not in deleted_ids}
    for identity in deleted_ids:
        task_statuses[identity] = "cancelled"
    for ref in artifact_refs(project_path, registered=registered):
        path = str(ref.get("path") or "")
        if path:
            by_path[path] = ref
            by_id[str(ref.get("artifact_id") or "")] = ref
            if ref.get("alias_path"):
                by_path[ref["alias_path"]] = ref
    from backend.services.files.file_location_service import overlay
    overlay(project_path, by_path, by_id)
    return by_path, by_id, task_statuses


def _producer_from_output_path(path: str) -> str:
    match = _ACTION_OUTPUT_RE.match(str(path or ""))
    return str(match.group("action_id") or "").strip() if match else ""


def _artifact_is_ready(
    project_path: str,
    entry: dict[str, Any],
    task_statuses: dict[str, str],
) -> bool:
    producer = str(
        entry.get("producer_action_id") or entry.get("task_id") or ""
    ).strip()
    producer_status = str(entry.get("producer_status") or task_statuses.get(producer, ""))
    path = str(entry.get("path") or "").strip()
    exists = False
    if path:
        try:
            exists = (Path(project_path).expanduser().resolve() / Path(path)).exists()
        except Exception:
            exists = False
    availability = str(entry.get("availability") or entry.get("status") or "").strip().lower()
    if availability == 'trashed':
        return False
    producer_done = producer_status in _SUCCESS_STATUSES
    if entry.get('location_revision'):
        return producer_done and exists
    if entry.get("producer_execution_run_id"):
        return producer_done and exists
    if producer_status:
        return producer_done and (availability == "available" or exists)
    return availability == "available" and exists


def resolve_action_dependencies(
    project_path: str,
    *,
    action_id: str,
    inputs: list[Any] | tuple[Any, ...] | None,
    producer_index=None,
) -> dict[str, Any]:
    """Derive task edges from Input -> registered Output relationships."""

    by_path, by_id, task_statuses = producer_index or _artifact_producer_index(project_path)
    known_actions = set(task_statuses)
    dependencies: list[str] = []
    unmet: list[str] = []
    input_refs: list[dict[str, Any]] = []

    for raw in list(inputs or [])[:100]:
        source_text = str(
            raw.get("artifact_id") or raw.get("uri") or raw.get("path") or ""
            if isinstance(raw, dict)
            else raw or ""
        ).strip()
        artifact_id = ""
        entry: dict[str, Any] | None = None
        if source_text.startswith("artifact://"):
            artifact_id = source_text.removeprefix("artifact://").strip("/")
            entry = by_id.get(artifact_id)
        path = canonical_project_output_path(
            raw,
            project_path=project_path,
        )
        if path and entry is None:
            entry = by_path.get(path)
        inferred_producer = _producer_from_output_path(path or "")
        if entry is None and inferred_producer and inferred_producer in known_actions:
            entry = {
                "artifact_id": artifact_id_for_path(project_path, path or ""),
                "path": path,
                "producer_action_id": inferred_producer,
                "availability": "available" if task_statuses.get(inferred_producer) in _SUCCESS_STATUSES else "planned",
            }
        producer = str(
            (entry or {}).get("producer_action_id")
            or (entry or {}).get("task_id")
            or ""
        ).strip()
        prior_run = producer == action_id and bool((entry or {}).get("producer_execution_run_id"))
        if producer and (producer != action_id or prior_run) and _ACTION_ID_RE.fullmatch(producer):
            if producer != action_id and producer not in dependencies:
                dependencies.append(producer)
            ready = _artifact_is_ready(project_path, entry or {}, task_statuses)
            if prior_run:
                ready = bool(path and (Path(project_path) / path).exists())
            if not ready and producer != action_id and producer not in unmet:
                unmet.append(producer)
            input_refs.append(
                {
                    "input": source_text,
                    "kind": "prior_run" if prior_run else "task_output",
                    "artifact_id": str((entry or {}).get("artifact_id") or "").strip() or None,
                    "path": str((entry or {}).get("path") or path or "").strip() or None,
                    "producer_action_id": producer,
                    **({"producer_execution_run_id": entry["producer_execution_run_id"]} if entry and entry.get("producer_execution_run_id") else {}),
                    "availability": "available" if ready else "planned",
                }
            )
        else:
            input_refs.append(
                {
                    "input": source_text,
                    "kind": "project_input",
                    "path": path,
                    "producer_action_id": None,
                    "availability": "external",
                }
            )

    return {
        "dependencies": dependencies,
        "input_refs": input_refs,
        "unmet_dependencies": unmet,
        "dependency_status": "waiting_upstream" if unmet else "ready",
    }


def dependency_readiness(
    project_path: str,
    action: dict[str, Any] | None,
    *, producer_index=None,
) -> dict[str, Any]:
    """Check a frozen dependency set without allowing its edges to drift."""

    source = dict(action or {}) if isinstance(action, dict) else {}
    frozen_dependencies = [
        str(item).strip()
        for item in list(source.get("dependencies") or [])
        if str(item).strip()
    ]
    _by_path, _by_id, task_statuses = producer_index or _artifact_producer_index(project_path)
    unmet: list[str] = []
    for entry in source.get("input_refs") or []:
        if not isinstance(entry, dict) or entry.get("kind") != "prior_run":
            continue
        located = _by_id.get(str(entry.get("artifact_id") or ""))
        if not located or located.get("producer_execution_run_id") != entry.get("producer_execution_run_id") or not (Path(project_path) / str(located.get("path") or "")).exists():
            unmet.append(str(entry.get("producer_execution_run_id") or "missing_prior_run"))
    for dependency_id in frozen_dependencies:
        entries = [dict(item) for item in source.get("input_refs") or []
                   if isinstance(item, dict) and item.get("producer_action_id") == dependency_id] or [{
            "producer_action_id": dependency_id,
            "availability": "planned",
        }]
        for entry in entries:
            indexed = _by_id.get(str(entry.get("artifact_id") or "")) or _by_path.get(str(entry.get("path") or ""))
            candidate = dict(indexed or entry)
            candidate["producer_action_id"] = dependency_id
            frozen_run = entry.get("producer_execution_run_id")
            if (frozen_run and candidate.get("producer_execution_run_id") != frozen_run) or not _artifact_is_ready(project_path, candidate, task_statuses):
                if dependency_id not in unmet:
                    unmet.append(dependency_id)
    return {
        "dependencies": frozen_dependencies,
        "unmet_dependencies": unmet,
        "dependency_status": "waiting_upstream" if unmet else "ready",
    }


def reconcile_plan_task_dependencies(
    project_path: str,
    plan: dict[str, Any] | None,
) -> tuple[dict[str, Any] | None, bool]:
    """Backfill/display derived edges for plans created before this contract."""

    if not isinstance(plan, dict) or not isinstance(plan.get("nodes"), list):
        return plan, False
    next_plan = deepcopy(plan)
    changed = False
    producer_index = _artifact_producer_index(project_path)
    for node in next_plan.get("nodes") or []:
        if not isinstance(node, dict):
            continue
        if str(node.get("type") or "").strip().lower() != "execution_action":
            continue
        action_id = str(node.get("action_id") or node.get("id") or "").strip()
        if not action_id:
            continue
        if node.get("input_refs"):
            # Existing contracts are pinned; an upstream rerun must not rebind them.
            projection = dependency_readiness(project_path, node, producer_index=producer_index)
            for key, value in projection.items():
                if node.get(key) != value:
                    node[key] = value
                    changed = True
            continue
        projection = resolve_action_dependencies(
            project_path,
            action_id=action_id,
            inputs=list(node.get("inputs") or []),
            producer_index=producer_index,
        )
        for key in (
            "dependencies",
            "input_refs",
            "unmet_dependencies",
            "dependency_status",
        ):
            value = projection.get(key)
            if node.get(key) != value:
                node[key] = value
                changed = True
    return next_plan, changed
