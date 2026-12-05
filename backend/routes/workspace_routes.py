from __future__ import annotations

import json
import os

from flask import Blueprint, jsonify, request

from backend.services.biolab.biomanager.biomanager_goal_service import load_goal_profile
from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    load_profile_text,
    read_artifact_records,
    read_memory_summary,
)
from backend.services.biolab.workspace.workspace_paths import ensure_biolab_dir
from backend.services.shared.chat_history_archive_service import (
    read_history_events,
    read_history_messages,
)
from backend.services.shared.plan_normalization_service import ensure_plan_worker_assignments

workspace_bp = Blueprint("workspace", __name__, url_prefix="/api/workspace")


@workspace_bp.route("/load", methods=["GET"])
def load_workspace_bundle():
    folder = str(request.args.get("folder") or "").strip()
    if not folder:
        return jsonify({"code": 400, "msg": "Missing folder"}), 400
    if not os.path.isdir(folder):
        return jsonify({"code": 400, "msg": f"Invalid folder: {folder}"}), 400

    from backend.services.mapcore.binding import resolve
    bound = resolve(folder)
    if bound:
        # Loading a live map must not run the old assignment/goal repair writers.
        from backend.services.mapcore.project_facade import workspace_bundle
        return jsonify({'code': 200, 'msg': 'ok', 'data': workspace_bundle(bound)})

    ensure_biolab_dir(folder)
    plan_data = load_plan_json(folder)
    if isinstance(plan_data, dict):
        before = json.dumps(plan_data, ensure_ascii=False, sort_keys=True)
        ensure_plan_worker_assignments(plan_data)
        if json.dumps(plan_data, ensure_ascii=False, sort_keys=True) != before:
            from backend.services.biolab.workspace.workspace_bundle_service import save_plan_json

            save_plan_json(folder, plan_data)
    chat_events = read_history_events(folder)
    chat_messages = read_history_messages(folder)
    profile_text = load_profile_text(folder)
    memory_summary = read_memory_summary(folder)
    artifacts = read_artifact_records(folder, limit=200)
    goals_payload = load_goal_profile(folder)

    return jsonify(
        {
            "code": 200,
            "msg": "ok",
            "data": {
                "folder": folder,
                "plan": plan_data,
                "chat_events": chat_events,
                "chat_messages": chat_messages,
                "profile": profile_text,
                "memory_summary": memory_summary,
                "artifacts": artifacts,
                "goals": goals_payload,
            },
        }
    )
