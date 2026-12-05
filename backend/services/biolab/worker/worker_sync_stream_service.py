from __future__ import annotations

import json
import queue
import threading
from pathlib import Path

from flask import Response, jsonify, stream_with_context

from backend.services.biolab.worker.worker_execution_service import (
    prepare_worker_context as prepare_worker_context_impl,
)
from backend.services.biolab.worker.worker_execution_service import (
    run_worker_task_sync as run_worker_task_sync_impl,
)
from backend.services.shared.logging_service import get_logger, to_log_message

logger = get_logger(__name__)


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


def log_error(*parts):
    logger.error(to_log_message(*parts))


def build_worker_sync_stream_response(
    data,
    *,
    get_or_create_worker_record,
    fetch_metatext_context,
    record_package_install,
    append_chat_history,
    container_manager,
    worker_memory,
    worker_system_prompt,
):
    data = data or {}

    task_id = data.get("task_id")
    instruction = data.get("instruction")
    worker_type = data.get("worker_type")
    worker_name_input = data.get("worker_name")
    persona_prompt = data.get("persona_prompt", "You are a helpful assistant.")
    selected_roster_entry_id = str(data.get("selected_roster_entry_id") or "").strip()

    if not instruction or not worker_type:
        return jsonify({"error": "Missing instruction or worker_type"}), 400

    # Resolve worker record for meta (best-effort).
    worker_id = 0
    binding_source = None
    try:
        worker_record, _, binding_source = get_or_create_worker_record(
            worker_type,
            worker_name_input,
            persona_prompt,
            data.get("worker_id"),
            current_folder=str(data.get("current_folder") or ""),
            roster_entry_id=selected_roster_entry_id or None,
            task_id=str(task_id or "").strip() or None,
        )
        worker_id = int(getattr(worker_record, "id", 0) or 0)
    except Exception as e:
        log_warning("[Worker Sync] Failed to resolve worker record:", e)

    event_queue: queue.Queue[dict] = queue.Queue()
    done_event = threading.Event()
    result_box: dict[str, dict] = {}

    def _prepare_worker_context(data):
        return prepare_worker_context_impl(
            data,
            get_or_create_worker_record=get_or_create_worker_record,
            fetch_metatext_context=fetch_metatext_context,
            container_manager=container_manager,
            worker_memory=worker_memory,
        )

    def _log_callback(folder, task_id, worker_type, log_type, content, extra_data=None):
        event_queue.put(
            {
                "type": log_type,
                "data": str(content),
                "extra": extra_data,
                "task_id": task_id,
                "worker_type": worker_type,
            }
        )

    def _runner():
        project_base_dir = str(Path(__file__).resolve().parents[4])
        result_box["result"] = run_worker_task_sync_impl(
            data,
            push_log_callback=_log_callback,
            prepare_worker_context_fn=_prepare_worker_context,
            append_chat_history=append_chat_history,
            container_manager=container_manager,
            worker_memory=worker_memory,
            worker_system_prompt=worker_system_prompt,
            project_base_dir=project_base_dir,
        )
        done_event.set()

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()

    def generate_stream():
        gateway_envelope = (
            data.get("_gateway_envelope")
            if isinstance(data.get("_gateway_envelope"), dict)
            else {}
        )
        gateway_binding = (
            data.get("_gateway_binding_decision")
            if isinstance(data.get("_gateway_binding_decision"), dict)
            else {}
        )
        meta_json = json.dumps(
            {
                "type": "meta",
                "worker_id": worker_id,
                "worker_type": worker_type,
                "task_id": task_id,
                "execution_mode": data.get("execution_mode"),
                "run_id": data.get("run_id"),
                "binding_source": binding_source,
                "selected_roster_entry_id": selected_roster_entry_id or None,
                "gateway_project_id": gateway_envelope.get("project_id"),
                "gateway_message_id": gateway_envelope.get("message_id"),
                "gateway_session_id": gateway_binding.get("session_id"),
                "binding_decision_id": gateway_binding.get("decision_id"),
                "gateway_binding_source": gateway_binding.get("binding_source"),
                "specialist_instance_id": gateway_binding.get(
                    "specialist_instance_id"
                ),
            },
            ensure_ascii=False,
        )
        yield f"data: {meta_json}\n\n"
        yield f"data: {json.dumps({'type': 'log', 'data': 'Analyzing task and metadata...'}, ensure_ascii=False)}\n\n"

        while not done_event.is_set() or not event_queue.empty():
            try:
                event = event_queue.get(timeout=0.25)
            except queue.Empty:
                continue

            event_type = str(event.get("type") or "log")
            payload = event.get("data")
            extra = event.get("extra")

            if event_type == "stream_chunk":
                yield f"data: {json.dumps({'type': 'content', 'data': payload}, ensure_ascii=False)}\n\n"
                continue

            if extra:
                yield f"data: {json.dumps({'type': event_type, 'data': payload, 'extra': extra}, ensure_ascii=False)}\n\n"
            else:
                yield f"data: {json.dumps({'type': event_type, 'data': payload}, ensure_ascii=False)}\n\n"

        result = result_box.get("result") or {}
        status = str(result.get("status") or "").lower()
        if status == "success":
            yield f"data: {json.dumps({'type': 'done', 'data': {'message': 'Execution successful', 'output': result.get('stdout', ''), 'execution_session': result.get('execution_session'), 'execution_plan_steps': result.get('execution_plan_steps') or []}}, ensure_ascii=False)}\n\n"
        else:
            err_msg = result.get("error") or "Worker failed to complete task."
            yield f"data: {json.dumps({'type': 'error', 'data': {'message': err_msg, 'last_error': err_msg, 'escalation_required': True, 'execution_session': result.get('execution_session'), 'execution_plan_steps': result.get('execution_plan_steps') or []}}, ensure_ascii=False)}\n\n"

    return Response(stream_with_context(generate_stream()), mimetype="text/event-stream")
