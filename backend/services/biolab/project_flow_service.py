from __future__ import annotations

import copy
import json
import os
import re
import time
from typing import Any

import redis
from flask import Response, stream_with_context
from flask_socketio import SocketIO

from app_config import CONFIG
from backend.services.biolab.task_identity_service import ensure_node_task_identity
from backend.services.biolab.execution_action_projection_service import ACTION_LIFECYCLE_FIELDS
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.openai_client_service import get_model_name_for_role
from backend.services.shared.plan_runtime_service import _compute_plan_status

logger = get_logger(__name__)


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


socketio = SocketIO(message_queue=CONFIG.redis_url)
PLAN_UPDATE_CHANNEL = "plan_updates"

try:
    redis_client = redis.Redis(
        host=CONFIG.redis_host,
        port=CONFIG.redis_port,
        db=CONFIG.redis_db,
        decode_responses=True,
    )
    redis_client.ping()
    log_info("[ProjectFlow][Redis] Connected successfully.")
except Exception as e:
    log_warning("[ProjectFlow][Redis] Connection failed:", e)
    redis_client = None

_PROJECT_FLOW_DELTA_PATTERNS = [
    re.compile(r"<project_flow_delta>\s*(?P<body>.*?)\s*</project_flow_delta>", re.DOTALL | re.IGNORECASE),
    re.compile(r"\[project_flow_delta\]\s*(?P<body>.*?)\s*\[/project_flow_delta\]", re.DOTALL | re.IGNORECASE),
]

_TERMINAL_DONE = {"success", "done", "completed", "succeeded"}
_ALLOWED_UPDATE_FIELDS = {
    "label",
    "step_name",
    "worker_type",
    "selected_roster_entry_id",
    "selected_worker_id",
    "selected_worker_name",
    "binding_locked",
    "instruction",
    "inputs",
    "dependencies",
    "expected_outputs",
    "outputs",
    "evidence",
    "summary",
    "execution_summary",
    "resolved_input_manifest",
    "task_scientific_result",
    "error_log",
    "status",
    "tool",
    "reasoning",
    "description",
}


def ts_ms() -> int:
    return int(time.time() * 1000)


def annotate_plan_worker_model(plan_data: dict | None) -> dict | None:
    """Return a display copy with the current Settings worker model attached.

    WorkerCenter records do not store a per-worker model; runtime calls use the
    shared Settings route named `worker`.  The Project Flow UI should therefore
    show that live route instead of an old/hard-coded model label.
    """
    if not isinstance(plan_data, dict):
        return plan_data
    next_plan = copy.deepcopy(plan_data)
    try:
        worker_model = str(get_model_name_for_role("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini")) or "").strip()
    except Exception:
        worker_model = str(CONFIG.openai_model_worker or "gpt-5-mini").strip()
    if worker_model:
        next_plan["worker_model"] = worker_model
        roster = next_plan.get("team_roster")
        if isinstance(roster, list):
            for item in roster:
                if isinstance(item, dict) and not str(item.get("model") or "").strip():
                    item["model"] = worker_model
    return next_plan


def publish_plan_update(folder_path: str, plan_data: dict):
    """Publish a Project Flow/Plan update to Redis PubSub and WebSocket clients."""
    try:
        display_plan = annotate_plan_worker_model(plan_data) if isinstance(plan_data, dict) else plan_data
        from backend.services.files.task_summary_language_service import english_task_summaries
        display_plan = english_task_summaries(folder_path, display_plan)
        message = {
            "folder": folder_path,
            "plan": display_plan,
            "timestamp": ts_ms(),
        }
        if redis_client:
            try:
                redis_client.publish(PLAN_UPDATE_CHANNEL, json.dumps(message, ensure_ascii=False))
            except Exception as pubsub_err:
                log_warning("[ProjectFlow] Redis publish failed:", pubsub_err)
        socketio.emit("plan_update", message, room=folder_path)
        log_info("[ProjectFlow] Published plan update for folder:", folder_path)
    except Exception as e:
        log_warning("[ProjectFlow] Publish failed:", e)


def filter_plan_for_stream(plan_data: dict | None) -> dict | None:
    """Return a compact Project Flow payload suitable for SSE updates."""
    if not isinstance(plan_data, dict):
        return None

    filtered = {
        "plan_name": plan_data.get("plan_name"),
        "plan_status": plan_data.get("plan_status"),
        "current_focus": plan_data.get("current_focus"),
        "next_actions": plan_data.get("next_actions", []),
        "blockers": plan_data.get("blockers", []),
        "decisions": plan_data.get("decisions", []),
        "team_roster": plan_data.get("team_roster", []),
        "finding_summary": plan_data.get("finding_summary"),
        "scientific_findings": plan_data.get("scientific_findings"),
        "nodes": [],
    }

    for node in plan_data.get("nodes", []) or []:
        if not isinstance(node, dict):
            continue
        filtered["nodes"].append({
            **{key: node[key] for key in ACTION_LIFECYCLE_FIELDS if key in node and key not in {
                "tool_calls", "run_history", "output_bundle", "actual_output_refs", "evidence", "outputs",
            }},
            **{key: node[key] for key in ("type", "action_id", "task_no") if key in node},
            "id": node.get("id"),
            "label": node.get("label"),
            "step_name": node.get("step_name"),
            "worker_type": node.get("worker_type"),
            "selected_worker_id": node.get("selected_worker_id"),
            "selected_worker_name": node.get("selected_worker_name"),
            "selected_roster_entry_id": node.get("selected_roster_entry_id"),
            "status": node.get("status"),
            "hybrid_state": node.get("hybrid_state"),
            "expected_outputs": node.get("expected_outputs", []),
            "outputs": node.get("outputs", []),
            "evidence": node.get("evidence", []),
            "finding_summary": node.get("finding_summary"),
            "resolved_input_manifest": node.get("resolved_input_manifest"),
            "task_scientific_result": node.get("task_scientific_result"),
            "required_packages": node.get("required_packages", []),
            "required_skills": node.get("required_skills", []),
            "required_tools": node.get("required_tools", []),
            "capability_preflight": node.get("capability_preflight"),
            "error_log": str(node.get("error_log") or "")[:200],
        })

    return filtered


def build_plan_stream_response(folder: str) -> Response:
    """Create the SSE response used by Project Flow plan streams."""
    folder = str(folder or "").strip()

    def generate():
        if redis_client is None:
            yield "data: " + json.dumps({"type": "error", "message": "Redis unavailable"}) + "\n\n"
            return

        pubsub = redis_client.pubsub()
        pubsub.subscribe(PLAN_UPDATE_CHANNEL)
        log_info("[ProjectFlow][SSE] Client connected, folder:", folder)
        yield "data: " + json.dumps({"type": "connected", "folder": folder, "timestamp": ts_ms()}) + "\n\n"

        try:
            for message in pubsub.listen():
                if message.get("type") != "message":
                    continue
                try:
                    data = json.loads(message.get("data") or "{}")
                except json.JSONDecodeError:
                    continue
                if folder and data.get("folder") != folder:
                    continue
                payload = {
                    "type": "plan_update",
                    "folder": data.get("folder"),
                    "plan": filter_plan_for_stream(data.get("plan")),
                    "timestamp": data.get("timestamp"),
                }
                from backend.services.files.task_summary_language_service import english_task_summaries
                payload['plan'] = english_task_summaries(folder, payload['plan'])
                yield "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"
        except GeneratorExit:
            log_info("[ProjectFlow][SSE] Client disconnected, folder:", folder)
        except Exception as e:
            log_warning("[ProjectFlow][SSE] Stream error:", e)
            yield "data: " + json.dumps({"type": "error", "message": str(e)}) + "\n\n"
        finally:
            pubsub.unsubscribe(PLAN_UPDATE_CHANNEL)
            pubsub.close()

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


def normalize_project_awareness_status(raw_status: Any) -> str:
    status = str(raw_status or "").strip().lower().replace("_", "-")
    if status in _TERMINAL_DONE:
        return "done"
    if status in {"running", "queued", "in-progress", "active"}:
        return "running"
    if status in {"error", "failed", "fail", "blocked"}:
        return "blocked"
    if status in {"cancelled", "canceled"}:
        return "cancelled"
    if status == "skipped":
        return "skipped"
    if status in {"accepted", "pending", "ready", "idle"}:
        return "accepted"
    return "proposed"


def _as_text_list(value: Any, *, max_items: int = 20) -> list[str]:
    if not isinstance(value, list):
        return []
    out: list[str] = []
    seen: set[str] = set()
    for item in value[:max_items]:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def build_worker_project_awareness_text(plan_data: dict | None, *, max_nodes: int = 18) -> str:
    """Compact a living project flow into a worker-facing awareness snapshot.

    This is durable project awareness so long
    worker chats do not become the only source of truth.
    """
    if not isinstance(plan_data, dict) or not isinstance(plan_data.get("nodes"), list):
        return "(no project plan yet; propose only a lightweight skeleton before executing detailed steps)"

    plan_name = str(plan_data.get("plan_name") or plan_data.get("name") or "Current project").strip() or "Current project"
    plan_status = str(plan_data.get("plan_status") or "").strip()
    lines: list[str] = [f"Plan: {plan_name}" + (f" ({plan_status})" if plan_status else "")]
    nodes = [node for node in plan_data.get("nodes", []) if isinstance(node, dict)]
    if not nodes:
        lines.append("- No task nodes yet. Start with a transparent proposed skeleton, then promote nodes when execution/evidence exists.")
        return "\n".join(lines)

    grouped: dict[str, list[str]] = {
        "done": [],
        "running": [],
        "blocked": [],
        "accepted": [],
        "proposed": [],
        "skipped": [],
        "cancelled": [],
    }
    for node in nodes[:max_nodes]:
        node_id = str(node.get("id") or "").strip()
        label = str(node.get("label") or node.get("step_name") or node_id or "Untitled step").strip()
        status = normalize_project_awareness_status(node.get("status") or node.get("hybrid_state"))
        outputs = _as_text_list(node.get("outputs"), max_items=3)
        evidence = _as_text_list(node.get("evidence"), max_items=3)
        expected_outputs = _as_text_list(node.get("expected_outputs"), max_items=2)
        evidence_bits: list[str] = []
        if outputs:
            evidence_bits.append("outputs=" + ", ".join(outputs))
        if evidence:
            evidence_bits.append("evidence=" + ", ".join(evidence))
        if not evidence_bits and expected_outputs and status in {"proposed", "accepted", "running"}:
            evidence_bits.append("expected=" + ", ".join(expected_outputs))
        summary = str(node.get("execution_summary") or node.get("summary") or "").strip()
        if summary and status in {"done", "blocked"}:
            evidence_bits.append(summary[:180])
        text = f"{node_id or '(no-id)'} | {label}" + (f" | {'; '.join(evidence_bits)}" if evidence_bits else "")
        grouped.setdefault(status, []).append(text)

    labels = [
        ("running", "Active now"),
        ("blocked", "Blocked/failed"),
        ("done", "Done with evidence"),
        ("accepted", "Accepted/not started"),
        ("proposed", "Proposed/transparent"),
        ("skipped", "Skipped"),
        ("cancelled", "Cancelled"),
    ]
    for key, title in labels:
        items = grouped.get(key) or []
        if not items:
            continue
        lines.append(f"{title}:")
        lines.extend(f"- {item}" for item in items[:8])
    if len(nodes) > max_nodes:
        lines.append(f"... {len(nodes) - max_nodes} more nodes omitted")
    lines.append("Rule: proposed nodes are tentative/transparent; only done nodes with evidence/artifacts are factual completed work.")
    return "\n".join(lines)


def extract_project_flow_delta(raw_text: str) -> tuple[str, dict[str, Any] | None]:
    """Extract an optional worker-authored project_flow_delta JSON block.

    Returns (reply_without_delta_block, parsed_delta_or_none). Invalid JSON is
    stripped from the visible reply but ignored as state update input.
    """
    working = str(raw_text or "")
    for pattern in _PROJECT_FLOW_DELTA_PATTERNS:
        match = pattern.search(working)
        if not match:
            continue
        body = str(match.group("body") or "").strip()
        cleaned = pattern.sub("", working, count=1).strip()
        try:
            parsed = json.loads(body)
        except Exception:
            return cleaned, None
        return cleaned, parsed if isinstance(parsed, dict) else None
    return working.strip(), None


def _humanize_project_flow_label(value: str) -> str:
    text = str(value or "").strip().replace("-", "_")
    if not text:
        return "Untitled step"
    words = [word for word in text.split("_") if word]
    if not words:
        return text
    return " ".join(word[:1].upper() + word[1:] for word in words)


def _iter_project_data_files(project_path: str, *, max_files: int = 300) -> list[str]:
    project_path = str(project_path or "").strip()
    if not project_path:
        return []
    try:
        from backend.services.biolab.worker.container_runtime_service import (
            resolve_project_data_dir,
        )

        _project_root, project_data_dir = resolve_project_data_dir(project_path)
        data_abs = os.path.abspath(project_data_dir)
    except Exception:
        data_abs = os.path.abspath(project_path)
    if not os.path.isdir(data_abs):
        return []

    rows: list[str] = []
    for root, dirs, files in os.walk(data_abs):
        dirs[:] = sorted(
            d for d in dirs
            if d not in {".biolab", ".git", "__pycache__", ".pytest_cache", ".ruff_cache"}
        )
        rel_root = os.path.relpath(root, data_abs)
        depth = 0 if rel_root in {".", ""} else len(rel_root.split(os.sep))
        if depth >= 4:
            dirs[:] = []
        for name in sorted(files):
            if name.startswith("."):
                continue
            rel = os.path.relpath(os.path.join(root, name), data_abs).replace(os.sep, "/")
            rows.append(rel)
            if len(rows) >= max_files:
                return rows
    return rows


def _infer_existing_project_inputs(project_path: str, text: str, *, max_items: int = 20) -> list[str]:
    haystack = str(text or "")
    if not haystack.strip():
        return []
    lowered_haystack = haystack.lower()
    inferred: list[str] = []
    for rel in _iter_project_data_files(project_path):
        basename = os.path.basename(rel)
        matched = any(
            candidate and (candidate in haystack or candidate.lower() in lowered_haystack)
            for candidate in (rel, basename)
        )
        if matched and rel not in inferred:
            inferred.append(rel)
        if len(inferred) >= max_items:
            break
    return inferred


def _normalize_node_for_project_flow(
    node: dict[str, Any],
    *,
    default_status: str = "proposed",
    project_path: str = "",
) -> dict[str, Any]:
    next_node = copy.deepcopy(node)
    node_id = str(next_node.get("id") or "").strip()
    if node_id:
        next_node["id"] = node_id
    raw_label = str(next_node.get("label") or next_node.get("step_name") or "").strip()
    label = raw_label or _humanize_project_flow_label(node_id)
    if node_id and raw_label == node_id:
        label = _humanize_project_flow_label(node_id)
    next_node["label"] = label or "Untitled step"
    if project_path:
        ensure_node_task_identity(next_node, project_path=project_path)
    status = normalize_project_awareness_status(next_node.get("status") or default_status)
    next_node["status"] = "success" if status == "done" else ("error" if status == "blocked" else status)

    description = str(next_node.get("description") or next_node.get("summary") or "").strip()
    instruction = str(next_node.get("instruction") or "").strip()
    if not instruction:
        instruction = description or str(next_node.get("label") or node_id or "").strip()
    next_node["instruction"] = instruction

    inputs = _as_text_list(next_node.get("inputs"), max_items=50)
    if not inputs and project_path:
        inputs = _infer_existing_project_inputs(
            project_path,
            "\n".join(
                str(next_node.get(key) or "")
                for key in ("instruction", "description", "summary", "label", "step_name")
            ),
            max_items=50,
        )
    next_node["inputs"] = inputs
    next_node["dependencies"] = _as_text_list(next_node.get("dependencies"), max_items=50)
    expected_outputs = _as_text_list(next_node.get("expected_outputs"), max_items=20)
    if not expected_outputs and node_id:
        output_key = str(next_node.get("task_no") or node_id).strip()
        expected_outputs = [f"outputs/{output_key}/report.md"]
    next_node["expected_outputs"] = expected_outputs
    if node_id and not str(next_node.get("output_dir") or "").strip():
        next_node["output_dir"] = f"outputs/{next_node.get('task_no') or node_id}"
    next_node["evidence"] = _as_text_list(next_node.get("evidence"), max_items=20)
    outputs = _as_text_list(next_node.get("outputs"), max_items=50)
    if normalize_project_awareness_status(next_node.get("status")) == "done":
        next_node["outputs"] = outputs
    else:
        next_node["outputs"] = []
    return {k: v for k, v in next_node.items() if v not in (None, "")}


def apply_project_flow_delta(
    plan_data: dict[str, Any] | None,
    delta: dict[str, Any],
    *,
    worker_type: str = "",
    project_path: str = "",
) -> tuple[dict[str, Any], bool]:
    """Apply a constrained worker-authored project flow delta.

    Supported delta shape:
      {"plan_name": str?, "current_focus": str?, "add_nodes": [], "update_nodes": [], "decisions": [], "blockers": [], "next_actions": []}
    """
    if not isinstance(delta, dict):
        return (plan_data if isinstance(plan_data, dict) else {"nodes": []}), False
    next_plan: dict[str, Any] = copy.deepcopy(plan_data) if isinstance(plan_data, dict) else {"plan_name": "Worker-centered project flow", "team_roster": [], "nodes": []}
    nodes = next_plan.get("nodes")
    if not isinstance(nodes, list):
        nodes = []
        next_plan["nodes"] = nodes
    changed = False

    for field in ("plan_name", "current_focus"):
        value = str(delta.get(field) or "").strip()
        if value and next_plan.get(field) != value:
            next_plan[field] = value
            changed = True

    existing_ids = {str(node.get("id") or "").strip() for node in nodes if isinstance(node, dict)}
    added_node_count = 0
    for raw in delta.get("add_nodes") or []:
        if added_node_count >= 1:
            break
        if not isinstance(raw, dict):
            continue
        node = _normalize_node_for_project_flow(raw, default_status="proposed", project_path=project_path)
        node_id = str(node.get("id") or "").strip()
        if not node_id:
            node_id = f"node_{len(nodes) + 1}"
            while node_id in existing_ids:
                node_id = f"node_{len(nodes) + 2}"
            node["id"] = node_id
        if node_id in existing_ids:
            continue
        if worker_type and not str(node.get("worker_type") or "").strip():
            node["worker_type"] = worker_type
        nodes.append(node)
        existing_ids.add(node_id)
        added_node_count += 1
        changed = True

    node_map = {str(node.get("id") or "").strip(): node for node in nodes if isinstance(node, dict)}
    for raw in delta.get("update_nodes") or []:
        if not isinstance(raw, dict):
            continue
        node_id = str(raw.get("id") or raw.get("node_id") or "").strip()
        target = node_map.get(node_id)
        if not node_id or not target:
            continue
        for key, value in raw.items():
            if key == "node_id" or key not in _ALLOWED_UPDATE_FIELDS:
                continue
            if key in {"inputs", "dependencies", "expected_outputs", "outputs", "evidence"}:
                value = _as_text_list(value, max_items=50)
            elif key == "status":
                status = normalize_project_awareness_status(value)
                value = "success" if status == "done" else ("error" if status == "blocked" else status)
            if key == "outputs" and normalize_project_awareness_status(raw.get("status") or target.get("status")) != "done":
                value = []
            if target.get(key) != value:
                target[key] = value
                changed = True

    for list_field in ("decisions", "blockers", "next_actions"):
        incoming = _as_text_list(delta.get(list_field), max_items=50)
        if not incoming:
            continue
        current = _as_text_list(next_plan.get(list_field), max_items=200)
        merged = current[:]
        for item in incoming:
            if item not in merged:
                merged.append(item)
        if merged != current:
            next_plan[list_field] = merged
            changed = True

    if changed:
        next_plan["plan_status"] = _compute_plan_status(nodes)
    return next_plan, changed


def persist_project_flow_delta(project_path: str, delta: dict[str, Any], *, worker_type: str = "") -> tuple[dict[str, Any] | None, bool]:
    plan_data = load_plan_json(project_path)
    next_plan, changed = apply_project_flow_delta(plan_data, delta, worker_type=worker_type, project_path=project_path)
    if changed:
        save_plan_json(project_path, next_plan)
    return next_plan, changed
