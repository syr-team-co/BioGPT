from __future__ import annotations

import json
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.biolab.worker.worker_agent_turn_service import (
    has_live_turn_for_instance,
)
from backend.services.biolab.worker.worker_execution_session_service import (
    specialist_execution_runtime_activity,
)
from backend.services.session.specialist_chat_run_service import (
    specialist_chat_run_service,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.specialist.specialist_system_service import specialist_system

logger = get_logger(__name__)

_INSTANCE_ID = re.compile(r"^spi_[a-f0-9]{12,32}$")
_START_LOCK = threading.RLock()
_STOP_EVENT = threading.Event()
_REAPER_THREAD: threading.Thread | None = None


def _env_bool(name: str, default: bool) -> bool:
    raw = str(os.getenv(name, "1" if default else "0") or "").strip().lower()
    return raw not in {"0", "false", "no", "off", "disabled"}


def _env_seconds(name: str, default: int, minimum: int) -> int:
    try:
        return max(minimum, int(os.getenv(name, str(default)) or default))
    except (TypeError, ValueError):
        return max(minimum, int(default))


def _parse_time(value: Any) -> datetime | None:
    clean = str(value or "").strip()
    if not clean:
        return None
    if clean.endswith("Z"):
        clean = clean[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(clean)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def _latest_time(values: list[Any]) -> datetime | None:
    parsed = [row for row in (_parse_time(value) for value in values) if row is not None]
    return max(parsed) if parsed else None


def _mapcore_runtime_active(project_path: str, instance_id: str) -> bool:
    # A paused Task Agent still owns its execution context. Legacy heartbeat
    # files cannot see these Runs; consult current authoritative SQL records.
    from sqlalchemy import select
    from backend.services.mapcore import schema as db
    from backend.services.mapcore.binding import resolve
    bound = resolve(project_path)
    if bound is None:
        return False
    with bound.store.read_snapshot() as conn:
        return conn.execute(select(db.entities.c.entity_id).where(
            db.entities.c.project_id == bound.project_id,
            db.entities.c.entity_type == 'execution_run', db.entities.c.deleted.is_(False),
            db.entities.c.owner_id == instance_id,
            db.entities.c.payload['runtime_active'].as_boolean().is_(True)).limit(1)).first() is not None


class SpecialistRuntimeIdleReaper:
    """Stop idle Specialist containers without losing unsaved environments."""

    def __init__(
        self,
        *,
        app_root: str | Path | None = None,
        idle_ttl_seconds: int | None = None,
        warm_session_ttl_seconds: int | None = None,
        orphan_ttl_seconds: int | None = None,
    ) -> None:
        self.app_root = Path(
            app_root or Path(__file__).resolve().parents[3]
        ).resolve()
        self.idle_ttl_seconds = int(
            idle_ttl_seconds
            if idle_ttl_seconds is not None
            else _env_seconds("SPECIALIST_RUNTIME_IDLE_TTL_SECONDS", 1800, 60)
        )
        self.warm_session_ttl_seconds = int(
            warm_session_ttl_seconds
            if warm_session_ttl_seconds is not None
            else _env_seconds("SPECIALIST_RUNTIME_WARM_TTL_SECONDS", 14400, 300)
        )
        self.orphan_ttl_seconds = int(
            orphan_ttl_seconds
            if orphan_ttl_seconds is not None
            else _env_seconds("SPECIALIST_RUNTIME_ORPHAN_TTL_SECONDS", 86400, 3600)
        )

    def _instance_files(self) -> list[Path]:
        files: list[Path] = []
        project_root = self.app_root / "files"
        if project_root.is_dir():
            files.extend(
                project_root.glob(
                    "*/.biolab/specialists/instances/spi_*/instance.json"
                )
            )
        management_root = self.app_root / ".specialist_management"
        if management_root.is_dir():
            files.extend(
                management_root.glob(
                    "worker_*/.biolab/specialists/instances/spi_*/instance.json"
                )
            )
        return sorted({path.resolve() for path in files if path.is_file()})

    @staticmethod
    def _read_instance(path: Path) -> dict[str, Any] | None:
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict):
            return None
        instance_id = str(payload.get("instance_id") or "").strip().lower()
        project_path = str(payload.get("project_path") or "").strip()
        workspace_path = str(payload.get("workspace_path") or "").strip()
        if not _INSTANCE_ID.fullmatch(instance_id) or not project_path or not workspace_path:
            return None
        return payload

    @staticmethod
    def _container_for(instance_id: str):
        client = ContainerManager._get_client()
        if client is None:
            return None
        try:
            container = client.containers.get(
                ContainerManager.get_specialist_container_name(instance_id)
            )
            reload_fn = getattr(container, "reload", None)
            if callable(reload_fn):
                reload_fn()
            return container
        except Exception:
            return None

    def _inspect_instance(self, payload: dict[str, Any], *, now: datetime) -> dict[str, Any]:
        instance_id = str(payload.get("instance_id") or "").strip()
        project_path = str(payload.get("project_path") or "").strip()
        workspace_path = str(payload.get("workspace_path") or "").strip()
        worker_id = int(payload.get("legacy_worker_id") or 0)
        container = self._container_for(instance_id)
        if container is None or str(getattr(container, "status", "") or "").lower() != "running":
            return {"decision": "not_running", "instance_id": instance_id}

        # Stopping a tracked instance retains its writable container layer.
        # Dirty environments must not keep consuming RAM indefinitely; the
        # marker stays set until an explicit snapshot/sync operation.

        chat_activity = specialist_chat_run_service.activity_for_specialist(
            project_path,
            specialist_instance_id=instance_id,
        )
        if bool(chat_activity.get("active")):
            return {"decision": "protected_chat", "instance_id": instance_id}
        if worker_id > 0 and has_live_turn_for_instance(worker_id, instance_id):
            return {"decision": "protected_agent_turn", "instance_id": instance_id}

        if _mapcore_runtime_active(project_path, instance_id):
            return {"decision": "protected_execution", "instance_id": instance_id}

        execution_activity = specialist_execution_runtime_activity(
            project_path,
            instance_id,
        )
        if bool(execution_activity.get("active")):
            return {"decision": "protected_execution", "instance_id": instance_id}

        active_runtime = specialist_system.runtime.engine.active_for_specialist(
            project_path,
            instance_id,
        )
        resource_started_at = ""
        attrs = getattr(container, "attrs", {})
        if isinstance(attrs, dict):
            state = attrs.get("State") if isinstance(attrs.get("State"), dict) else {}
            resource_started_at = str(state.get("StartedAt") or "")
        last_activity = _latest_time([
            payload.get("last_started_at"),
            payload.get("updated_at"),
            (active_runtime or {}).get("last_activity_at"),
            (active_runtime or {}).get("updated_at"),
            chat_activity.get("last_activity_at"),
            execution_activity.get("last_activity_at"),
            resource_started_at,
        ]) or now
        warm = bool(execution_activity.get("has_execution_session"))
        ttl_seconds = (
            self.warm_session_ttl_seconds if warm else self.idle_ttl_seconds
        )
        idle_seconds = max(0.0, (now - last_activity).total_seconds())
        if idle_seconds < ttl_seconds:
            return {
                "decision": "within_ttl",
                "instance_id": instance_id,
                "idle_seconds": int(idle_seconds),
                "ttl_seconds": ttl_seconds,
                "warm_execution_session": warm,
            }

        specialist_system.stop_instance(
            project_path=project_path,
            instance_id=instance_id,
        )
        return {
            "decision": "stopped_idle",
            "instance_id": instance_id,
            "idle_seconds": int(idle_seconds),
            "ttl_seconds": ttl_seconds,
            "warm_execution_session": warm,
        }

    def _reap_untracked(self, tracked_ids: set[str], *, now: datetime) -> list[dict[str, Any]]:
        client = ContainerManager._get_client()
        if client is None:
            return []
        try:
            containers = client.containers.list(
                all=False,
                filters={"label": "biolab.runtime_kind=specialist_instance"},
            )
        except Exception:
            return []
        rows: list[dict[str, Any]] = []
        for container in containers:
            attrs = getattr(container, "attrs", {})
            config = attrs.get("Config") if isinstance(attrs, dict) and isinstance(attrs.get("Config"), dict) else {}
            labels = config.get("Labels") if isinstance(config.get("Labels"), dict) else {}
            instance_id = str(labels.get("biolab.specialist_instance_id") or "").strip().lower()
            if not _INSTANCE_ID.fullmatch(instance_id) or instance_id in tracked_ids:
                continue
            try:
                worker_id = int(labels.get("biolab.legacy_worker_id") or labels.get("biolab.worker_id") or 0)
            except (TypeError, ValueError):
                worker_id = 0
            if worker_id > 0 and has_live_turn_for_instance(worker_id, instance_id):
                rows.append({"decision": "protected_untracked_agent_turn", "instance_id": instance_id})
                continue
            state = attrs.get("State") if isinstance(attrs, dict) and isinstance(attrs.get("State"), dict) else {}
            started_at = _parse_time(state.get("StartedAt")) or now
            age_seconds = max(0.0, (now - started_at).total_seconds())
            if age_seconds < self.orphan_ttl_seconds:
                continue
            name = str(getattr(container, "name", "") or "").strip()
            if name and ContainerManager.stop_container_by_name(name):
                rows.append({
                    "decision": "removed_untracked",
                    "instance_id": instance_id,
                    "age_seconds": int(age_seconds),
                })
        return rows

    def run_once(self, *, now: datetime | None = None) -> dict[str, Any]:
        checked_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        rows: list[dict[str, Any]] = []
        tracked_ids: set[str] = set()
        for path in self._instance_files():
            payload = self._read_instance(path)
            if payload is None:
                continue
            instance_id = str(payload.get("instance_id") or "").strip()
            tracked_ids.add(instance_id)
            try:
                rows.append(self._inspect_instance(payload, now=checked_at))
            except Exception as exc:  # noqa: BLE001 - one instance cannot stop the reaper
                rows.append({
                    "decision": "error",
                    "instance_id": instance_id,
                    "error": str(exc)[:1000],
                })
        rows.extend(self._reap_untracked(tracked_ids, now=checked_at))
        stopped = [
            row for row in rows
            if row.get("decision") in {"stopped_idle", "removed_untracked"}
        ]
        if stopped:
            logger.info(to_log_message("[RuntimeIdleReaper] reclaimed", stopped))
        return {
            "checked_at": checked_at.isoformat(timespec="milliseconds"),
            "tracked_instances": len(tracked_ids),
            "stopped_count": len(stopped),
            "decisions": rows,
        }


def start_runtime_idle_reaper() -> threading.Thread | None:
    global _REAPER_THREAD
    if not _env_bool("SPECIALIST_RUNTIME_IDLE_REAPER_ENABLED", True):
        return None
    with _START_LOCK:
        if _REAPER_THREAD is not None and _REAPER_THREAD.is_alive():
            return _REAPER_THREAD
        _STOP_EVENT.clear()
        interval_seconds = _env_seconds(
            "SPECIALIST_RUNTIME_REAPER_INTERVAL_SECONDS",
            60,
            15,
        )
        initial_delay = min(interval_seconds, 30)

        def _loop() -> None:
            reaper = SpecialistRuntimeIdleReaper()
            if _STOP_EVENT.wait(initial_delay):
                return
            while not _STOP_EVENT.is_set():
                try:
                    reaper.run_once()
                except Exception as exc:  # noqa: BLE001 - keep lifecycle service alive
                    logger.warning(to_log_message("[RuntimeIdleReaper] scan failed:", exc))
                if _STOP_EVENT.wait(interval_seconds):
                    return

        _REAPER_THREAD = threading.Thread(
            target=_loop,
            name="specialist-runtime-idle-reaper",
            daemon=True,
        )
        _REAPER_THREAD.start()
        return _REAPER_THREAD


def stop_runtime_idle_reaper() -> None:
    _STOP_EVENT.set()
