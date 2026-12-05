from __future__ import annotations

import hashlib
import re
import threading
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.services.observer.observer_engine import ObserverEngine, observer_engine
from backend.services.runtime.domain import (
    RUNTIME_STATUSES,
    RUNTIME_TRANSITIONS,
    RuntimeNotFoundError,
    RuntimeTransitionError,
    RuntimeVersionConflictError,
    utc_now_iso,
)
from backend.services.runtime.project_runtime_store import ProjectRuntimeStore
from backend.services.session.domain import SessionAuthorizationError, SessionVersionConflictError
from backend.services.session.session_engine import SessionEngine, session_engine

_SAFE_KEY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,191}$")
_LIFECYCLE_LOCK = threading.RLock()


@dataclass
class RuntimeLaunch:
    runtime: dict[str, Any]
    session: dict[str, Any]
    specialist: Any
    native_handle: Any = None
    reused: bool = False

    def to_dict(self) -> dict[str, Any]:
        specialist = (
            self.specialist.to_dict()
            if hasattr(self.specialist, "to_dict")
            else deepcopy(self.specialist)
        )
        return {
            "runtime": deepcopy(self.runtime),
            "session": deepcopy(self.session),
            "specialist": specialist,
            "reused": bool(self.reused),
        }


class RuntimeEngine:
    """Coordinate replaceable execution resources without owning Session decisions."""

    def __init__(
        self,
        *,
        backend: Any,
        store: ProjectRuntimeStore | None = None,
        sessions: SessionEngine | None = None,
        observer: ObserverEngine | None = None,
    ) -> None:
        self.backend = backend
        self.store = store or ProjectRuntimeStore()
        self.sessions = sessions or session_engine
        self.observer = observer or observer_engine

    @staticmethod
    def project_id_for_path(project_path: str) -> str:
        root = Path(project_path).expanduser().resolve()
        normalized = str(root).replace("\\", "/").rstrip("/").lower()
        return f"prj_{hashlib.sha256(normalized.encode('utf-8')).hexdigest()[:16]}"

    @staticmethod
    def _key(value: str) -> str:
        clean = str(value or "").strip()
        if not _SAFE_KEY.fullmatch(clean):
            raise ValueError("idempotency_key must be a safe identifier")
        return clean

    @staticmethod
    def _phase_key(base: str, phase: str) -> str:
        digest = hashlib.sha256(f"{base}|{phase}".encode("utf-8")).hexdigest()[:32]
        return f"runtime:{phase}:{digest}"

    @staticmethod
    def _runtime_id(
        *, project_id: str, session_id: str, specialist_instance_id: str, generation: int
    ) -> str:
        seed = f"{project_id}|{session_id}|{specialist_instance_id}|{generation}"
        return "rtm_" + hashlib.sha256(seed.encode("utf-8")).hexdigest()[:20]

    @staticmethod
    def _require_runtime(state: dict[str, Any], runtime_id: str) -> dict[str, Any]:
        runtime = state.get("runtimes", {}).get(runtime_id)
        if not isinstance(runtime, dict):
            raise RuntimeNotFoundError(runtime_id)
        return deepcopy(runtime)

    @staticmethod
    def _check_version(runtime: dict[str, Any], expected_version: int) -> None:
        actual = int(runtime.get("runtime_version") or 0)
        if int(expected_version) != actual:
            raise RuntimeVersionConflictError(
                runtime_id=str(runtime.get("runtime_id") or ""),
                expected_version=int(expected_version),
                actual_version=actual,
            )

    @staticmethod
    def _transition(runtime: dict[str, Any], target_status: str) -> None:
        current = str(runtime.get("status") or "")
        target = str(target_status or "").strip().lower()
        if target not in RUNTIME_STATUSES:
            raise ValueError(f"Unsupported Runtime status: {target}")
        if target == current:
            return
        if target not in RUNTIME_TRANSITIONS.get(current, set()):
            raise RuntimeTransitionError(
                runtime_id=str(runtime.get("runtime_id") or ""),
                current_status=current,
                target_status=target,
            )
        runtime["status"] = target

    @staticmethod
    def _bump(runtime: dict[str, Any]) -> None:
        runtime["runtime_version"] = int(runtime.get("runtime_version") or 0) + 1
        runtime["updated_at"] = utc_now_iso()

    def _ensure_specialist_session(
        self,
        project_path: str,
        *,
        project_id: str,
        instance: Any,
        actor_id: str,
    ) -> dict[str, Any]:
        parent = self.sessions.ensure_project_session(
            project_path,
            project_id=project_id,
            actor_id=actor_id,
        )
        return self.sessions.create_session(
            project_path,
            project_id=project_id,
            session_type="specialist",
            title=f"Specialist: {getattr(instance, 'specialist_name', '') or instance.instance_id}",
            parent_session_id=parent["session_id"],
            context={
                "specialist_instance_id": instance.instance_id,
                "specialist_profile_id": instance.profile_id,
                "worker_id": instance.legacy_worker_id,
            },
            actor_id=actor_id,
            idempotency_key=f"runtime-session:{instance.instance_id}",
        )

    def _next_generation(self, project_path: str, session: dict[str, Any]) -> int:
        generations = [
            int(row.get("generation") or 0)
            for row in self.store.runtimes(project_path)
            if str(row.get("session_id") or "") == str(session.get("session_id") or "")
        ]
        generations.append(int(session.get("runtime_generation") or 0))
        return max(generations or [0]) + 1

    def _create_starting(
        self,
        project_path: str,
        *,
        runtime_id: str,
        project_id: str,
        session: dict[str, Any],
        instance: Any,
        generation: int,
        actor_id: str,
        key: str,
    ) -> tuple[dict[str, Any], bool]:
        resolved_path = str(self.store.project_root(project_path))

        def build(_state: dict[str, Any]) -> dict[str, Any]:
            now = utc_now_iso()
            runtime = {
                "schema": "syrbiogpt.runtime.record.v1",
                "runtime_id": runtime_id,
                "project_id": project_id,
                "project_path": resolved_path,
                "session_id": session["session_id"],
                "session_type": session.get("session_type"),
                "specialist_instance_id": instance.instance_id,
                "specialist_profile_id": instance.profile_id,
                "worker_id": instance.legacy_worker_id,
                "runtime_kind": "docker_specialist",
                "backend": "legacy_worker_docker",
                "generation": int(generation),
                "runtime_version": 1,
                "status": "starting",
                "resource": {},
                "health": {"status": "starting", "available": False},
                "last_error": None,
                "session_sync_status": "pending",
                "created_at": now,
                "updated_at": now,
                "started_at": None,
                "stopped_at": None,
            }
            return {
                "event_type": "runtime.starting",
                "runtime": runtime,
                "result": {"runtime": deepcopy(runtime)},
            }

        result, reused = self.store.transact(
            project_path,
            idempotency_key=self._phase_key(key, "starting"),
            runtime_id=runtime_id,
            actor_id=actor_id,
            builder=build,
        )
        return deepcopy(result["runtime"]), reused

    def _update(
        self,
        project_path: str,
        runtime_id: str,
        *,
        expected_version: int,
        event_type: str,
        target_status: str | None,
        updates: dict[str, Any],
        actor_id: str,
        key: str,
    ) -> dict[str, Any]:
        def build(state: dict[str, Any]) -> dict[str, Any]:
            runtime = self._require_runtime(state, runtime_id)
            self._check_version(runtime, expected_version)
            if target_status:
                self._transition(runtime, target_status)
            self._bump(runtime)
            runtime.update(deepcopy(updates))
            return {
                "event_type": event_type,
                "runtime": runtime,
                "result": {"runtime": deepcopy(runtime)},
            }

        result, _ = self.store.transact(
            project_path,
            idempotency_key=self._phase_key(key, event_type),
            runtime_id=runtime_id,
            actor_id=actor_id,
            builder=build,
        )
        runtime = deepcopy(result["runtime"])
        self._observe(project_path, runtime, event_type, key)
        return runtime

    def start_specialist(
        self,
        *,
        project_path: str,
        instance_id: str,
        project_id: str = "",
        actor_id: str = "user",
        idempotency_key: str = "",
    ) -> RuntimeLaunch:
        with _LIFECYCLE_LOCK:
            clean_project_id = str(project_id or "").strip() or self.project_id_for_path(
                project_path
            )
            instance = self.backend.get_instance(
                project_path=project_path,
                instance_id=instance_id,
            )
            session = self._ensure_specialist_session(
                project_path,
                project_id=clean_project_id,
                instance=instance,
                actor_id=actor_id,
            )
            existing = self.store.active_for_session(project_path, session["session_id"])
            if existing is not None:
                native_handle = self.backend.native_handle(existing)
                if native_handle is None:
                    # A Runtime record can outlive its Docker resource after a
                    # daemon restart or idle reap. Reconcile it before creating
                    # the next generation instead of returning a dead handle.
                    self.probe_runtime(
                        project_path=project_path,
                        runtime_id=str(existing["runtime_id"]),
                        actor_id="runtime-engine",
                    )
                    session = self.sessions.get(project_path, session["session_id"])
                    existing = None
                else:
                    existing = self.touch_runtime(
                        project_path=project_path,
                        runtime_id=str(existing["runtime_id"]),
                        actor_id=actor_id,
                        reason="Specialist Runtime reused",
                    )
            if existing is not None:
                return RuntimeLaunch(
                    runtime=existing,
                    session=self.sessions.get(project_path, session["session_id"]),
                    specialist=instance,
                    native_handle=native_handle,
                    reused=True,
                )

            generation = self._next_generation(project_path, session)
            runtime_id = self._runtime_id(
                project_id=clean_project_id,
                session_id=session["session_id"],
                specialist_instance_id=instance.instance_id,
                generation=generation,
            )
            supplied_key = str(idempotency_key or "").strip()
            key = self._key(
                supplied_key or f"runtime:start:{instance.instance_id}:g{generation}"
            )
            starting, reused = self._create_starting(
                project_path,
                runtime_id=runtime_id,
                project_id=clean_project_id,
                session=session,
                instance=instance,
                generation=generation,
                actor_id=actor_id,
                key=key,
            )
            self._observe(project_path, starting, "runtime.starting", key)
            try:
                launched = dict(
                    self.backend.start(project_path=project_path, instance_id=instance.instance_id)
                )
                specialist = launched.get("specialist") or instance
                resource = deepcopy(launched.get("snapshot") or {})
                native_handle = launched.get("native_handle")
                running = self._update(
                    project_path,
                    runtime_id,
                    expected_version=int(starting["runtime_version"]),
                    event_type="runtime.running",
                    target_status="running",
                    updates={
                        "resource": resource,
                        "health": {
                            "status": "healthy",
                            "available": True,
                            "native_status": resource.get("native_status") or "running",
                        },
                        "started_at": utc_now_iso(),
                        "last_activity_at": utc_now_iso(),
                        "last_activity_reason": "Specialist Runtime started",
                        "last_error": None,
                    },
                    actor_id=actor_id,
                    key=key,
                )
            except Exception as exc:
                failed = self._update(
                    project_path,
                    runtime_id,
                    expected_version=int(starting["runtime_version"]),
                    event_type="runtime.failed",
                    target_status="failed",
                    updates={
                        "health": {"status": "failed", "available": False},
                        "last_error": str(exc),
                    },
                    actor_id=actor_id,
                    key=key,
                )
                self._suspend_session_after_failure(project_path, session, failed, actor_id)
                raise RuntimeError(
                    f"Failed to start Runtime for Specialist {instance.instance_id}: {exc}"
                ) from exc

            try:
                attached = self.sessions.attach_runtime(
                    project_path,
                    session["session_id"],
                    expected_version=int(session["session_version"]),
                    runtime_handle={
                        "runtime_id": runtime_id,
                        "runtime_kind": running["runtime_kind"],
                        "specialist_instance_id": instance.instance_id,
                        "container_id": resource.get("container_id"),
                        "container_name": resource.get("container_name"),
                        "native_status": resource.get("native_status"),
                        "state": "running",
                    },
                    actor_id="runtime-engine",
                    idempotency_key=f"runtime-attach:{runtime_id}",
                )
            except Exception as exc:
                self._update(
                    project_path,
                    runtime_id,
                    expected_version=int(running["runtime_version"]),
                    event_type="runtime.session_sync_failed",
                    target_status="degraded",
                    updates={
                        "session_sync_status": "failed",
                        "last_error": f"Session attachment failed: {exc}",
                    },
                    actor_id="runtime-engine",
                    key=key,
                )
                raise RuntimeError(
                    f"Runtime {runtime_id} started but Session attachment failed: {exc}"
                ) from exc

            synced = self._update(
                project_path,
                runtime_id,
                expected_version=int(running["runtime_version"]),
                event_type="runtime.session_attached",
                target_status=None,
                updates={
                    "session_sync_status": "attached",
                    "session_version": attached.get("session_version"),
                },
                actor_id="runtime-engine",
                key=key,
            )
            return RuntimeLaunch(
                runtime=synced,
                session=attached,
                specialist=specialist,
                native_handle=native_handle,
                reused=reused,
            )

    def stop_runtime(
        self,
        *,
        project_path: str,
        runtime_id: str,
        expected_version: int,
        actor_id: str = "user",
        reason: str = "",
        idempotency_key: str = "",
    ) -> dict[str, Any]:
        with _LIFECYCLE_LOCK:
            current = self.get(project_path, runtime_id)
            key = self._key(
                str(idempotency_key or "").strip()
                or f"runtime:stop:{runtime_id}:v{expected_version}"
            )
            stopping = self._update(
                project_path,
                runtime_id,
                expected_version=expected_version,
                event_type="runtime.stopping",
                target_status="stopping",
                updates={"stop_reason": str(reason or "").strip() or None},
                actor_id=actor_id,
                key=key,
            )
            try:
                self.backend.stop(stopping)
            except Exception as exc:
                self._update(
                    project_path,
                    runtime_id,
                    expected_version=int(stopping["runtime_version"]),
                    event_type="runtime.stop_failed",
                    target_status="failed",
                    updates={"last_error": str(exc)},
                    actor_id=actor_id,
                    key=key,
                )
                raise RuntimeError(f"Failed to stop Runtime {runtime_id}: {exc}") from exc
            stopped = self._update(
                project_path,
                runtime_id,
                expected_version=int(stopping["runtime_version"]),
                event_type="runtime.stopped",
                target_status="stopped",
                updates={
                    "health": {"status": "stopped", "available": False},
                    "stopped_at": utc_now_iso(),
                    "session_sync_status": "detach_pending",
                    "last_error": None,
                },
                actor_id=actor_id,
                key=key,
            )
            detached = self._detach_if_current(project_path, stopped, actor_id, reason)
            if detached:
                stopped = self._update(
                    project_path,
                    runtime_id,
                    expected_version=int(stopped["runtime_version"]),
                    event_type="runtime.session_detached",
                    target_status=None,
                    updates={
                        "session_sync_status": "detached",
                        "session_version": detached.get("session_version"),
                    },
                    actor_id="runtime-engine",
                    key=key,
                )
            return {"runtime": stopped, "session": detached, "previous": current}

    def probe_runtime(
        self,
        *,
        project_path: str,
        runtime_id: str,
        actor_id: str = "system",
    ) -> dict[str, Any]:
        with _LIFECYCLE_LOCK:
            current = self.get(project_path, runtime_id)
            if str(current.get("status") or "") in {"stopped", "failed"}:
                return current
            probe = dict(self.backend.probe(current) or {})
            native_status = str(probe.get("native_status") or "unknown").lower()
            if native_status == "running":
                target = "running"
            elif native_status in {"paused", "restarting", "created"}:
                target = "degraded"
            elif native_status in {"missing", "exited", "dead", "removing"}:
                target = "orphaned"
            else:
                target = "degraded"
            key = f"runtime:probe:{runtime_id}:v{current['runtime_version']}"
            updated = self._update(
                project_path,
                runtime_id,
                expected_version=int(current["runtime_version"]),
                event_type="runtime.probed",
                target_status=target,
                updates={
                    "resource": deepcopy(probe.get("snapshot") or current.get("resource") or {}),
                    "health": deepcopy(probe.get("health") or {}),
                    "last_probed_at": utc_now_iso(),
                },
                actor_id=actor_id,
                key=key,
            )
            if target == "orphaned":
                detached = self._detach_if_current(
                    project_path,
                    updated,
                    actor_id,
                    "Runtime resource disappeared",
                )
                if detached:
                    updated = self._update(
                        project_path,
                        runtime_id,
                        expected_version=int(updated["runtime_version"]),
                        event_type="runtime.session_detached",
                        target_status=None,
                        updates={
                            "session_sync_status": "detached",
                            "session_version": detached.get("session_version"),
                        },
                        actor_id="runtime-engine",
                        key=key,
                    )
            return updated

    def execute_command(
        self,
        *,
        project_path: str,
        runtime_id: str,
        command: str,
        workdir: str | None = None,
        actor_id: str = "system",
    ) -> dict[str, Any]:
        current = self.get(project_path, runtime_id)
        if str(current.get("status") or "") not in {"running", "degraded"}:
            raise RuntimeTransitionError(
                runtime_id=runtime_id,
                current_status=str(current.get("status") or ""),
                target_status="running",
            )
        result = dict(self.backend.execute(current, command, workdir=workdir) or {})
        digest = hashlib.sha256(str(command).encode("utf-8")).hexdigest()
        updated = self._update(
            project_path,
            runtime_id,
            expected_version=int(current["runtime_version"]),
            event_type="runtime.command.completed",
            target_status=None,
            updates={
                "last_command": {
                    "command_sha256": digest,
                    "exit_code": int(result.get("exit_code") or 0),
                    "actor_id": actor_id,
                    "completed_at": utc_now_iso(),
                },
                "last_activity_at": utc_now_iso(),
                "last_activity_reason": "Runtime command completed",
            },
            actor_id=actor_id,
            key=f"runtime:command:{runtime_id}:v{current['runtime_version']}:{digest[:16]}",
        )
        result["runtime"] = updated
        return result

    def touch_runtime(
        self,
        *,
        project_path: str,
        runtime_id: str,
        actor_id: str = "system",
        reason: str = "Runtime activity",
    ) -> dict[str, Any]:
        """Record user-visible Runtime activity for safe idle reclamation."""
        current = self.get(project_path, runtime_id)
        if str(current.get("status") or "") not in {"starting", "running", "degraded"}:
            return current
        now = utc_now_iso()
        return self._update(
            project_path,
            runtime_id,
            expected_version=int(current["runtime_version"]),
            event_type="runtime.activity",
            target_status=None,
            updates={
                "last_activity_at": now,
                "last_activity_reason": str(reason or "Runtime activity").strip()[:500],
            },
            actor_id=actor_id,
            key=f"runtime:activity:{runtime_id}:v{current['runtime_version']}",
        )

    def get(self, project_path: str, runtime_id: str) -> dict[str, Any]:
        runtime = self.store.runtime(project_path, runtime_id)
        if runtime is None:
            raise RuntimeNotFoundError(runtime_id)
        return runtime

    def list(self, project_path: str) -> list[dict[str, Any]]:
        return self.store.runtimes(project_path)

    def active_for_specialist(
        self, project_path: str, specialist_instance_id: str
    ) -> dict[str, Any] | None:
        return self.store.active_for_specialist(project_path, specialist_instance_id)

    def _detach_if_current(
        self,
        project_path: str,
        runtime: dict[str, Any],
        actor_id: str,
        reason: str,
    ) -> dict[str, Any] | None:
        session_id = str(runtime.get("session_id") or "")
        if not session_id:
            return None
        session = self.sessions.get(project_path, session_id)
        handle = dict(session.get("runtime_handle") or {})
        if str(handle.get("runtime_id") or "") != str(runtime.get("runtime_id") or ""):
            # A newer Runtime generation already owns this Session. The old
            # Runtime must never report or perform a detach against it.
            return None
        try:
            return self.sessions.detach_runtime(
                project_path,
                session_id,
                expected_version=int(session["session_version"]),
                expected_runtime_generation=int(session.get("runtime_generation") or 0),
                actor_id="runtime-engine",
                idempotency_key=f"runtime-detach:{runtime['runtime_id']}",
                reason=str(reason or "").strip() or f"Runtime stopped by {actor_id}",
            )
        except (SessionAuthorizationError, SessionVersionConflictError):
            return None

    def _suspend_session_after_failure(
        self,
        project_path: str,
        session: dict[str, Any],
        runtime: dict[str, Any],
        actor_id: str,
    ) -> None:
        try:
            current = self.sessions.get(project_path, session["session_id"])
            if str(current.get("status") or "") == "active":
                self.sessions.transition(
                    project_path,
                    current["session_id"],
                    target_status="suspended",
                    expected_version=int(current["session_version"]),
                    actor_id="runtime-engine",
                    idempotency_key=f"runtime-failed:{runtime['runtime_id']}",
                    reason=f"Runtime start failed for actor {actor_id}",
                )
        except Exception:
            pass

    def _observe(
        self,
        project_path: str,
        runtime: dict[str, Any],
        event_type: str,
        idempotency_key: str,
    ) -> None:
        try:
            self.observer.record(
                event_type=event_type,
                project_id=str(runtime.get("project_id") or ""),
                project_path=project_path,
                source="runtime_engine",
                subject_type="runtime",
                subject_id=str(runtime.get("runtime_id") or ""),
                session_id=str(runtime.get("session_id") or "") or None,
                payload={"runtime": deepcopy(runtime)},
                severity=(
                    "error"
                    if str(runtime.get("status") or "") == "failed"
                    else "warning"
                    if str(runtime.get("status") or "") in {"degraded", "orphaned"}
                    else "info"
                ),
                idempotency_key=self._phase_key(idempotency_key, f"observer:{event_type}"),
            )
        except Exception:
            pass
