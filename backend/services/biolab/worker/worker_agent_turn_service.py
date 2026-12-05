"""Durable, background-dispatched turn runner for WorkerCenter agent turns.

This is the openclaw-aligned replacement for the legacy in-memory ``_TRAIN_JOBS``
dict + raw ``threading.Thread`` machinery in ``worker_routes``. Key differences:

- **Durable status.** Every turn's status (running/done/error/cancelled) and its
  final reply are written to a JSON file under the worker's registry dir, so a
  backend restart no longer loses in-flight turns and ``/train/job_status`` can
  answer for any historical job id instead of 404-ing.
- **Background dispatch.** ``dispatch_agent_turn`` returns a ``job_id``
  immediately; the agent loop runs in a daemon thread and streams over the
  injected callbacks. The HTTP request no longer blocks for the whole turn, so
  long installs cannot trip the client's request timeout.
- **Cooperative + hard stop.** A stop is a stop-flag file (checked by the loop
  between steps) plus a container-side ``kill`` via the command pidfile, so a
  running command is actually interrupted, not just abandoned.
- **No Flask/SocketIO import.** Streaming/progress/completion are delivered
  through injected callbacks, keeping this unit testable.

The route layer wires ``on_output``/``on_progress`` to ``_push_worker_log`` and
``on_event`` to the socket ``done``/``error`` emit; it reads status via
``read_turn_status`` for the polling endpoint.
"""

from __future__ import annotations

import json
import os
import shlex
import threading
import time
import uuid
import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.biolab.worker.worker_agent_loop_service import run_worker_agent_turn, _summarize_tool_effects

PROJECT_ROOT = str(Path(__file__).resolve().parents[4])

OutputCallback = Callable[[str], None]
ProgressCallback = Callable[[str], None]
# on_event(status, record): called once when the turn reaches a terminal state.
EventCallback = Callable[[str, dict[str, Any]], None]
ToolEventCallback = Callable[[str, dict[str, Any]], None]

TERMINAL_STATUSES = {"done", "error", "cancelled"}
_LIVE_TURNS: set[tuple[int, str]] = set()
_LIVE_TURNS_LOCK = threading.RLock()


def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_id(value: Any) -> str:
    return "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in str(value or ""))[:120]


def new_turn_id(worker_id: int) -> str:
    return f"{int(worker_id or 0)}_{int(time.time())}_{uuid.uuid4().hex[:12]}"


def _worker_turns_dir(worker_id: int) -> str:
    path = os.path.join(
        PROJECT_ROOT, "instance", "biolab_registry", "workers", str(max(0, int(worker_id or 0))), "agent_turns"
    )
    os.makedirs(path, exist_ok=True)
    return path


def turn_pidfile(job_id: str) -> str:
    """Container-visible pidfile path for the running command of a turn."""
    return f"/tmp/agent_turn_{_safe_id(job_id) or 'unknown'}.pid"


def _status_path(worker_id: int, job_id: str) -> str:
    return os.path.join(_worker_turns_dir(worker_id), f"{_safe_id(job_id) or 'unknown'}.json")


def _stopflag_path(worker_id: int, job_id: str) -> str:
    return os.path.join(_worker_turns_dir(worker_id), f"{_safe_id(job_id) or 'unknown'}.stop")


def _pauseflag_path(worker_id: int, job_id: str) -> str:
    return os.path.join(_worker_turns_dir(worker_id), f"{_safe_id(job_id) or 'unknown'}.pause")


def write_turn_status(worker_id: int, job_id: str, record: dict[str, Any]) -> dict[str, Any]:
    """Atomically persist a turn status record."""
    payload = dict(record or {})
    payload["worker_id"] = int(worker_id or 0)
    payload["job_id"] = str(job_id)
    payload.setdefault("updated_at", _now_iso())
    path = _status_path(worker_id, job_id)
    tmp = f"{path}.tmp.{uuid.uuid4().hex[:8]}"
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass
    return payload


def read_turn_status(worker_id: int, job_id: str) -> dict[str, Any] | None:
    path = _status_path(worker_id, job_id)
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def list_running_turns(worker_id: int) -> list[str]:
    out: list[str] = []
    try:
        for name in os.listdir(_worker_turns_dir(worker_id)):
            if not name.endswith(".json"):
                continue
            rec = read_turn_status(worker_id, name[:-5])
            if rec and str(rec.get("status") or "") == "running":
                out.append(str(rec.get("job_id") or name[:-5]))
    except OSError:
        return out
    return out


def list_live_turns(worker_id: int) -> list[str]:
    """Return turns owned by this backend process, excluding stale records."""
    safe_worker_id = int(worker_id or 0)
    with _LIVE_TURNS_LOCK:
        return sorted(
            job_id
            for turn_worker_id, job_id in _LIVE_TURNS
            if turn_worker_id == safe_worker_id
        )


def has_live_turn_for_instance(worker_id: int, specialist_instance_id: str) -> bool:
    target = str(specialist_instance_id or "").strip()
    if not target:
        return False
    for job_id in list_live_turns(worker_id):
        record = read_turn_status(worker_id, job_id)
        if str((record or {}).get("specialist_instance_id") or "").strip() == target:
            return True
    return False


def _kill_turn_in_container(
    worker_id: int,
    job_id: str,
    *,
    turn_record: dict[str, Any] | None = None,
) -> bool:
    pidfile = turn_pidfile(job_id)
    try:
        client = ContainerManager._get_client()
        if client is None:
            return False
        specialist_instance_id = str(
            (turn_record or {}).get("specialist_instance_id") or ""
        ).strip()
        container_name = (
            ContainerManager.get_specialist_container_name(specialist_instance_id)
            if specialist_instance_id
            else ContainerManager.get_container_name(worker_id)
        )
        container = client.containers.get(container_name)
        q = shlex.quote(pidfile)
        kill_cmd = (
            f"pidfile={q}; "
            "if [ -s \"$pidfile\" ]; then "
            "pid=$(cat \"$pidfile\" 2>/dev/null || true); "
            "if [ -n \"$pid\" ]; then "
            "kill -TERM -$pid 2>/dev/null || kill -TERM $pid 2>/dev/null || true; "
            "sleep 0.5; "
            "kill -KILL -$pid 2>/dev/null || kill -KILL $pid 2>/dev/null || true; "
            "fi; rm -f \"$pidfile\"; fi"
        )
        container.exec_run(cmd=["bash", "-lc", kill_cmd])
        return True
    except Exception:
        return False


def request_turn_stop(worker_id: int, job_id: str) -> bool:
    """Stop a running turn: raise the stop flag, kill the live command, mark cancelled."""
    rec = read_turn_status(worker_id, job_id)
    if not rec or str(rec.get("status") or "") != "running":
        return False
    original = dict(rec)
    rec.update({
        "status": "cancelled",
        "success": False,
        "reply": str(rec.get("reply") or "The current task was stopped."),
        "finished_at": _now_iso(),
    })
    write_turn_status(worker_id, job_id, rec)
    try:
        Path(_stopflag_path(worker_id, job_id)).write_text("1", encoding="utf-8")
    except OSError:
        write_turn_status(worker_id, job_id, original)
        return False
    # Publish before the loop can acknowledge exit. Never overwrite its final
    # receipt afterwards, and never kill an already quiescent command boundary.
    if original.get("pause_state") != "paused":
        _kill_turn_in_container(worker_id, job_id, turn_record=original)
    return True


def request_turn_pause(worker_id: int, job_id: str, pause_token: str = "") -> bool:
    """Pause a running turn at the next model/tool boundary."""
    rec = read_turn_status(worker_id, job_id)
    if not rec or str(rec.get("status") or "") != "running":
        return False
    rec.update({"pause_requested": True, "pause_state": "pausing", "pause_requested_at": _now_iso()})
    write_turn_status(worker_id, job_id, rec)
    try:
        Path(_pauseflag_path(worker_id, job_id)).write_text(pause_token or uuid.uuid4().hex, encoding="utf-8")
    except OSError:
        return False
    return True


def request_turn_resume(worker_id: int, job_id: str) -> bool:
    """Resume a turn paused by :func:`request_turn_pause`."""
    rec = read_turn_status(worker_id, job_id)
    if not rec or str(rec.get("status") or "") != "running":
        return False
    rec.update({"pause_requested": False, "pause_state": "running", "resumed_at": _now_iso()})
    write_turn_status(worker_id, job_id, rec)
    try:
        os.remove(_pauseflag_path(worker_id, job_id))
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def _clear_stopflag(worker_id: int, job_id: str) -> None:
    try:
        path = _stopflag_path(worker_id, job_id)
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def _clear_pauseflag(worker_id: int, job_id: str) -> None:
    try:
        path = _pauseflag_path(worker_id, job_id)
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def dispatch_agent_turn(
    *,
    worker_id: int,
    worker: Any | None,
    user_message: str,
    roster_entry_id: str = "",
    specialist_instance_id: str = "",
    mode: str = "package-manager",
    work_dir: str = "",
    project_path: str = "",
    container_workdir: str = "",
    on_output: OutputCallback | None = None,
    on_progress: ProgressCallback | None = None,
    on_tool_event: ToolEventCallback | None = None,
    on_control_event: ToolEventCallback | None = None,
    on_event: EventCallback | None = None,
    gateway_context: dict[str, Any] | None = None,
    skill_playbook_override: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> str:
    """Start an agent turn in the background and return its durable job id."""
    safe_worker_id = int(worker_id or 0)
    job_id = new_turn_id(safe_worker_id)
    pidfile = turn_pidfile(job_id)
    on_output = on_output or _noop
    on_progress = on_progress or _noop
    on_tool_event = on_tool_event or _noop
    on_event = on_event or _noop
    clean_specialist_instance_id = str(specialist_instance_id or "").strip()
    clean_gateway_context = dict(gateway_context or {})

    write_turn_status(safe_worker_id, job_id, {
        "status": "running",
        "success": None,
        "reply": "",
        "environment_change_status": "none",
        "environment_changed": False,
        "pause_requested": False,
        "environment_changes": [],
        "workspace_changed": False,
        "profile_changed": False,
        "profile_saved_paths": [],
        "profile_changes": [],
        "profile_updated_at": None,
        "user_message": str(user_message or ""),
        "attachments": list(attachments or [])[:8],
        "mode": mode,
        "roster_entry_id": roster_entry_id,
        "specialist_instance_id": clean_specialist_instance_id or None,
        "gateway": clean_gateway_context or None,
        "started_at": _now_iso(),
    })

    def _should_stop() -> bool:
        task_root = str(clean_gateway_context.get("task_root_dir") or "")
        if task_root and project_path and not (Path(project_path) / task_root).is_dir():
            if not os.path.exists(_stopflag_path(safe_worker_id, job_id)):
                request_turn_stop(safe_worker_id, job_id)
            return True
        return os.path.exists(_stopflag_path(safe_worker_id, job_id))

    def _should_pause() -> bool:
        # This predicate is only evaluated by _wait_while_paused at safe model/
        # tool boundaries, not while a command is running.
        try:
            token = Path(_pauseflag_path(safe_worker_id, job_id)).read_text(encoding="utf-8")
        except FileNotFoundError:
            return False
        rec = read_turn_status(safe_worker_id, job_id) or {}
        if rec.get("acknowledged_pause_token") != token:
            ack = None
            if clean_gateway_context.get("execution_action_id"):
                from backend.services.biolab.worker.worker_execution_session_service import acknowledge_execution_action_pause
                ack = acknowledge_execution_action_pause(project_path or work_dir,
                    clean_gateway_context["execution_session_id"], clean_gateway_context["execution_action_id"],
                    clean_gateway_context.get("execution_run_id", ""), token)
                if not ack:
                    return os.path.exists(_pauseflag_path(safe_worker_id, job_id))
            write_turn_status(safe_worker_id, job_id, {**rec, "pause_state": "paused",
                "acknowledged_pause_token": token, "paused_at": _now_iso()})
            if ack and on_control_event:
                try:
                    on_control_event("paused", ack)
                except Exception:
                    logging.getLogger(__name__).exception("Failed to project acknowledged pause")
        return True

    def _run() -> None:
        environment_marker_written = False
        observed_calls: dict[str, dict[str, Any]] = {}

        def _handle_tool_event(phase: str, call: dict[str, Any]) -> None:
            nonlocal environment_marker_written
            key = str(call.get("call_id") or call.get("sequence") or len(observed_calls) + 1)
            observed_calls[key] = {**observed_calls.get(key, {}), **call, "status": phase if phase != "started" else "running"}
            trace = list(observed_calls.values())
            # Persist before notifying route/UI; terminal exceptions must not erase
            # already executed operations or their environment/profile changes.
            write_turn_status(safe_worker_id, job_id, {
                **(read_turn_status(safe_worker_id, job_id) or {}),
                "updated_at": _now_iso(),
                "tool_trace": trace, "steps": len(trace), **_summarize_tool_effects(trace),
            })
            if phase == "completed" and call.get("exit_code") == 0 and isinstance(call.get("skill_read"), dict):
                try:
                    from backend.services.specialist.skill_catalog_service import observe_skill_read
                    observe_skill_read(call["skill_read"], project_path=project_path or work_dir,
                        specialist_instance_id=clean_specialist_instance_id, call_id=str(call.get("call_id") or ""),
                        context={"mode": mode, "job_id": job_id,
                                 **{key: clean_gateway_context.get(key) for key in ("execution_session_id", "execution_action_id", "execution_run_id")}})
                except Exception:
                    logging.getLogger(__name__).exception("Failed to record successful Skill read")
            if (
                str(phase or "").strip().lower() == "completed"
                and call.get("environment_changed") is True
                and clean_specialist_instance_id
                and str(project_path or work_dir or "").strip()
            ):
                try:
                    from backend.services.specialist.specialist_system_service import (
                        specialist_system,
                    )

                    specialist_system.mark_project_environment_modified(
                        project_path=str(project_path or work_dir),
                        instance_id=clean_specialist_instance_id,
                        changes=[
                            {
                                "call_id": str(call.get("call_id") or ""),
                                "tool": str(call.get("tool") or "run_shell"),
                                "summary": str(
                                    call.get("decision_summary")
                                    or "Package environment changed"
                                )[:500],
                            }
                        ],
                        source="specialist_tool_call",
                    )
                    environment_marker_written = True
                except Exception:
                    # The terminal turn summary provides a second reconciliation
                    # attempt; the Tool Call event must still reach the UI.
                    pass
            on_tool_event(phase, call)

        try:
            result = run_worker_agent_turn(
                worker_id=safe_worker_id,
                worker=worker,
                user_message=user_message,
                roster_entry_id=roster_entry_id,
                specialist_instance_id=clean_specialist_instance_id,
                mode=mode,
                work_dir=work_dir,
                project_path=project_path or work_dir,
                container_workdir=container_workdir,
                pidfile=pidfile,
                on_output=on_output,
                on_progress=on_progress,
                on_tool_event=_handle_tool_event,
                should_stop=_should_stop,
                should_pause=_should_pause,
                skill_playbook_override=skill_playbook_override,
                attachments=attachments,
                gateway_context=clean_gateway_context,
            )
            if (
                result.get("environment_changed") is True
                and not environment_marker_written
                and clean_specialist_instance_id
                and str(project_path or work_dir or "").strip()
            ):
                try:
                    from backend.services.specialist.specialist_system_service import (
                        specialist_system,
                    )

                    specialist_system.mark_project_environment_modified(
                        project_path=str(project_path or work_dir),
                        instance_id=clean_specialist_instance_id,
                        changes=[
                            row
                            for row in (result.get("environment_changes") or [])
                            if isinstance(row, dict)
                        ],
                        source="specialist_tool_call",
                    )
                except Exception:
                    # The durable turn record still retains environment_changed;
                    # status reconciliation may repair the project marker later.
                    pass
            stopped = bool(result.get("stopped"))
            success = bool(result.get("success", True))
            status = "cancelled" if stopped else ("done" if success else "error")
            record = {
                "status": status,
                "success": success and not stopped,
                "reply": str(result.get("reply") or ""),
                "error": str(result.get("error") or ""),
                "termination_reason": result.get("termination_reason"),
                "engine": result.get("engine"),
                "tool_trace": result.get("tool_trace") or list(observed_calls.values()),
                "environment_change_status": str(
                    result.get("environment_change_status") or "none"
                ),
                "environment_changed": result.get("environment_changed") is True,
                "pause_requested": False,
                "environment_changes": result.get("environment_changes") or [],
                "workspace_changed": result.get("workspace_changed") is True,
                "profile_changed": result.get("profile_changed") is True,
                "profile_saved_paths": result.get("profile_saved_paths") or [],
                "profile_changes": result.get("profile_changes") or [],
                "profile_updated_at": result.get("profile_updated_at"),
                "steps": result.get("steps"),
                "started_at": None,
                "finished_at": _now_iso(),
                "user_message": str(user_message or ""),
                "attachments": list(attachments or [])[:8],
                "mode": mode,
                "roster_entry_id": roster_entry_id,
                "specialist_instance_id": clean_specialist_instance_id or None,
                "gateway": clean_gateway_context or None,
                "context_status": result.get("context_status"),
            }
            persisted = write_turn_status(safe_worker_id, job_id, record)
            on_event(status, persisted)
        except Exception as exc:  # noqa: BLE001 - durable failure record is required
            trace = list(observed_calls.values())
            record = {
                "status": "error",
                "success": False,
                "reply": f"Worker agent turn failed: {exc}",
                "error": str(exc),
                "tool_trace": trace,
                "steps": len(trace),
                "termination_reason": "loop_error",
                **_summarize_tool_effects(trace),
                "finished_at": _now_iso(),
                "user_message": str(user_message or ""),
                "attachments": list(attachments or [])[:8],
                "mode": mode,
                "roster_entry_id": roster_entry_id,
                "specialist_instance_id": clean_specialist_instance_id or None,
                "gateway": clean_gateway_context or None,
            }
            persisted = write_turn_status(safe_worker_id, job_id, record)
            on_event("error", persisted)
        finally:
            finished = read_turn_status(safe_worker_id, job_id) or {}
            write_turn_status(safe_worker_id, job_id, {**finished, "loop_exited_at": _now_iso(), "pause_requested": False})
            if clean_specialist_instance_id and str(project_path or work_dir or "").strip():
                try:
                    from backend.services.specialist.specialist_system_service import (
                        specialist_system,
                    )

                    specialist_system.runtime.touch(
                        project_path=str(project_path or work_dir),
                        instance_id=clean_specialist_instance_id,
                        reason="Specialist agent turn finished",
                    )
                except Exception:
                    pass
            _clear_stopflag(safe_worker_id, job_id)
            _clear_pauseflag(safe_worker_id, job_id)
            with _LIVE_TURNS_LOCK:
                _LIVE_TURNS.discard((safe_worker_id, job_id))

    with _LIVE_TURNS_LOCK:
        _LIVE_TURNS.add((safe_worker_id, job_id))
    threading.Thread(target=_run, name=f"agent-turn-{job_id}", daemon=True).start()
    return job_id
