from backend.services.biolab.workspace.workspace_bundle_service import (
    load_plan_json,
    save_plan_json,
)
from backend.services.shared.logging_service import get_logger, to_log_message

logger = get_logger(__name__)


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


def log_error(*parts):
    logger.error(to_log_message(*parts))


def _norm_text(value):
    return " ".join(str(value or "").strip().lower().split())


def tool_execute_next_task_impl(current_folder, task_id=None, *, get_db_objects):
    """Select and dispatch next runnable node to Celery worker."""
    try:
        plan_data = load_plan_json(current_folder)
        if not plan_data:
            return "No Project Flow plan found. Create or update task nodes first.", None

        nodes = plan_data.get("nodes") or []
        if not isinstance(nodes, list) or not nodes:
            return "Plan has no runnable nodes.", None

        log_info("  [BioLab] Current node statuses:")
        for n in nodes:
            log_info(f"    - ID: {n.get('id')} | Label: {n.get('label', '')} | Status: {n.get('status')}")

        target_node = None
        completed_ids = {
            n.get("id")
            for n in nodes
            if str(n.get("status", "")).lower().strip() in ("success", "succeeded", "completed")
        }
        if task_id:
            target_node = next((n for n in nodes if n.get("id") == task_id), None)
            if not target_node:
                return f"Node not found: task_id={task_id}", None
            task_status = str(target_node.get("status", "")).lower().strip()
            if task_status in ("success", "succeeded", "completed"):
                return f"Node {task_id} already completed. Skip duplicate dispatch.", None
            if task_status == "running":
                return f"Node {task_id} is already running. Please wait for completion.", None
            if task_status == "error":
                err_log = target_node.get("error_log", "")
                return (
                    f"Node {task_id} is in error state. Please revise plan before retry.\\n"
                    f"Error log: {str(err_log)[:500]}"
                ), None
            deps = target_node.get("dependencies") or []
            unmet = [d for d in deps if d not in completed_ids]
            if unmet:
                return f"Node {task_id} is blocked by dependencies: {unmet}", None
        else:
            # sequential auto-dispatch: never enqueue new node while another node is running
            any_running = any(str(n.get("status", "")).lower().strip() == "running" for n in nodes)
            if any_running:
                return "Task is already running in background. Please wait for completion.", None

            for n in nodes:
                status = str(n.get("status", "idle")).lower().strip()
                if status not in ("idle", "pending", "ready", "todo", "none", ""):
                    continue
                deps = n.get("dependencies") or []
                if all(d in completed_ids for d in deps):
                    target_node = n
                    break

            if not target_node:
                all_done = all(
                    str(n.get("status", "")).lower().strip() in ("success", "succeeded", "completed")
                    for n in nodes
                )
                if all_done:
                    return "All nodes are completed.", None
                return "No runnable node found (blocked by dependencies or already processed).", None

        node_id = str(target_node.get("id") or "").strip()
        if not node_id:
            return "Selected node has empty id.", None

        node_label = str(target_node.get("label") or node_id)
        worker_type = str(target_node.get("worker_type") or "default")
        instruction = str(target_node.get("instruction") or "")
        inputs = target_node.get("inputs") or []

        persona_prompt = "You are a helpful bioinformatics expert."
        team_roster = plan_data.get("team_roster") or []
        selected_roster_entry_id = str(target_node.get("selected_roster_entry_id") or "").strip()
        selected_worker_id = int(target_node.get("selected_worker_id") or 0)
        selected_worker_name = str(target_node.get("selected_worker_name") or "").strip()
        resolved_worker_name = selected_worker_name or None
        try:
            from backend.services.biolab.worker.worker_binding_service import (
                find_project_roster_binding,
            )

            binding = find_project_roster_binding(
                project_path=current_folder,
                worker_type=worker_type,
                plan_data=plan_data,
                roster_entry_id=selected_roster_entry_id or None,
                worker_id=selected_worker_id or None,
                worker_name=selected_worker_name or None,
                task_id=node_id,
            )
        except Exception:
            binding = None

        if isinstance(binding, dict):
            persona_prompt = str(binding.get("persona_prompt") or persona_prompt).strip() or persona_prompt
            resolved_worker_name = str(binding.get("worker_name") or resolved_worker_name or "").strip() or None
            selected_roster_entry_id = str(binding.get("roster_entry_id") or selected_roster_entry_id or "").strip()
            selected_worker_id = int(binding.get("worker_id") or selected_worker_id or 0)
        else:
            worker_type_key = _norm_text(worker_type).replace("_", "").replace("-", "").replace(".", "")
            matched_workers = []
            for worker in team_roster:
                roster_type_key = _norm_text(worker.get("worker_type")).replace("_", "").replace("-", "").replace(".", "")
                if roster_type_key == worker_type_key:
                    matched_workers.append(worker)
            if len(matched_workers) == 1:
                worker = matched_workers[0]
                persona_prompt = str(worker.get("persona_prompt") or persona_prompt).strip() or persona_prompt
                resolved_worker_name = str(worker.get("worker_name") or resolved_worker_name or "").strip() or None

        import re as _re
        safe_label = _re.sub(r"[^\\w\\u4e00-\\u9fff-]", "_", node_label)[:30]
        output_subdir = f"out/{node_id}_{safe_label}"

        from backend.routes.worker_routes import run_worker_task_async
        from backend.services.biolab.worker.worker_task_runner_service import dispatch_task
        worker_params = {
            "task_id": node_id,
            "instruction": instruction,
            "worker_type": worker_type,
            "worker_name": resolved_worker_name,
            "inputs": inputs,
            "current_folder": current_folder,
            "persona_prompt": persona_prompt,
            "output_dir": output_subdir,
        }
        if selected_roster_entry_id:
            worker_params["selected_roster_entry_id"] = selected_roster_entry_id
        if selected_worker_id > 0:
            worker_params["worker_id"] = selected_worker_id
            worker_params["selected_worker_id"] = selected_worker_id
        if selected_worker_name:
            worker_params["selected_worker_name"] = selected_worker_name

        try:
            for node in nodes:
                if node.get("id") == node_id:
                    node["status"] = "running"
                    node["outputs"] = []
                    break
            save_plan_json(current_folder, plan_data)
            try:
                from backend.services.biolab.workspace.workflow_run_bundle_service import (
                    sync_run_plan_bundle,
                )

                sync_run_plan_bundle(project_path=current_folder, plan_data=plan_data, event_type="PLAN_SYNC")
            except Exception:
                pass
        except Exception as update_err:
            log_info(f"  [execute_next_task] DB running update error: {update_err}")

        log_info(f"  [BioLab] Queueing durable task: worker={worker_type}, node={node_id}")
        try:
            async_result = dispatch_task(run_worker_task_async, worker_params)
        except Exception as dispatch_err:
            try:
                for node in nodes:
                    if node.get("id") == node_id:
                        node["status"] = "error"
                        node["error_log"] = str(dispatch_err)
                        break
                save_plan_json(current_folder, plan_data)
                try:
                    from backend.services.biolab.workspace.workflow_run_bundle_service import (
                        sync_run_plan_bundle,
                    )

                    sync_run_plan_bundle(project_path=current_folder, plan_data=plan_data, event_type="PLAN_SYNC")
                except Exception:
                    pass
            except Exception:
                pass
            return f"Task dispatch failed: {str(dispatch_err)}", target_node

        result_text = f"""Task has been dispatched to background queue.
Node: {node_label} (id: {node_id})
Worker: {worker_type}
Celery Task ID: {async_result.id}
Output dir: {output_subdir}/

The task is running in background. Please check Plan panel for status updates."""
        return result_text, target_node

    except Exception as e:
        log_info(f"  [execute_next_task] Error: {e}")
        import traceback
        traceback.print_exc()
        return f"Task dispatch failed: {str(e)}", None
