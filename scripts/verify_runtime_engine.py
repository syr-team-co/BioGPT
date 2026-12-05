from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.specialist.domain import SpecialistProfile
from backend.services.specialist.specialist_system_service import specialist_system


def _marker_path(project_path: str) -> Path:
    return Path(project_path) / ".biolab" / "runtime_engine" / "docker-e2e.json"


def _prepare(project_path: str) -> dict:
    project = Path(project_path)
    project.mkdir(parents=True, exist_ok=True)
    if not ContainerManager.image_exists(ContainerManager.BASE_WORKER_IMAGE):
        raise RuntimeError(
            f"Required Docker image is missing: {ContainerManager.BASE_WORKER_IMAGE}"
        )
    profile = SpecialistProfile(
        profile_id="sp_runtime_docker_e2e",
        name="Runtime Docker E2E",
        specialist_type="Verification",
        persona_prompt="Verify the managed Runtime lifecycle.",
        legacy_worker_id=1,
    )
    instance = specialist_system.instances.create_instance(
        project_path=str(project),
        profile=profile,
    )
    engine = specialist_system.runtime.engine
    launch = engine.start_specialist(
        project_path=str(project),
        instance_id=instance.instance_id,
        actor_id="docker-e2e",
        idempotency_key=f"docker-e2e:start:{instance.instance_id}",
    )
    command = engine.execute_command(
        project_path=str(project),
        runtime_id=launch.runtime["runtime_id"],
        command="printf runtime-e2e-ok",
        actor_id="docker-e2e",
    )
    if int(command.get("exit_code") or 0) != 0 or command.get("output") != "runtime-e2e-ok":
        raise RuntimeError(f"Runtime command verification failed: {command}")
    runtime = engine.probe_runtime(
        project_path=str(project),
        runtime_id=launch.runtime["runtime_id"],
        actor_id="docker-e2e",
    )
    if runtime.get("status") != "running":
        raise RuntimeError(f"Runtime did not become healthy: {runtime}")
    marker = {
        "project_path": str(project.resolve()),
        "project_id": runtime["project_id"],
        "runtime_id": runtime["runtime_id"],
        "runtime_version": runtime["runtime_version"],
        "session_id": runtime["session_id"],
        "specialist_instance_id": instance.instance_id,
        "container_id": (runtime.get("resource") or {}).get("container_id"),
        "generation": runtime["generation"],
    }
    marker_path = _marker_path(str(project))
    marker_path.parent.mkdir(parents=True, exist_ok=True)
    marker_path.write_text(
        json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return {"phase": "prepared", **marker, "command_output": command.get("output")}


def _api_runtime(api_base: str, project_path: str, runtime_id: str) -> dict:
    query = urlencode({"project_path": project_path})
    url = f"{api_base.rstrip('/')}/api/runtime/runtimes/{runtime_id}?{query}"
    with urlopen(url, timeout=15) as response:  # noqa: S310 - local smoke URL
        payload = json.load(response)
    if int(payload.get("code") or 0) != 200:
        raise RuntimeError(f"Runtime API verification failed: {payload}")
    return dict(payload.get("data") or {})


def _verify(project_path: str, api_base: str) -> dict:
    marker = json.loads(_marker_path(project_path).read_text(encoding="utf-8"))
    engine = specialist_system.runtime.engine
    engine.get(project_path, marker["runtime_id"])
    runtime = engine.probe_runtime(
        project_path=project_path,
        runtime_id=marker["runtime_id"],
        actor_id="docker-e2e-after-restart",
    )
    if runtime.get("status") != "running":
        raise RuntimeError(f"Runtime was not recovered after backend restart: {runtime}")
    if (runtime.get("resource") or {}).get("container_id") != marker["container_id"]:
        raise RuntimeError("Runtime container identity changed across backend restart")
    session = engine.sessions.get(project_path, marker["session_id"])
    if (session.get("runtime_handle") or {}).get("runtime_id") != runtime["runtime_id"]:
        raise RuntimeError("Session RuntimeHandle was not recovered")
    observer_state = engine.observer.state(project_path, project_id=marker["project_id"])
    if runtime["runtime_id"] not in (observer_state.get("runtimes") or {}):
        raise RuntimeError("Observer Runtime projection is missing")
    api_runtime = _api_runtime(api_base, project_path, runtime["runtime_id"])
    if api_runtime.get("runtime_id") != runtime["runtime_id"]:
        raise RuntimeError("Runtime API returned the wrong Runtime")
    stopped = engine.stop_runtime(
        project_path=project_path,
        runtime_id=runtime["runtime_id"],
        expected_version=int(runtime["runtime_version"]),
        actor_id="docker-e2e",
        reason="Docker E2E completed",
    )
    detached = stopped.get("session") or {}
    if stopped["runtime"].get("status") != "stopped":
        raise RuntimeError("Runtime did not stop")
    if detached.get("runtime_handle") is not None or detached.get("status") != "suspended":
        raise RuntimeError("Session did not detach after Runtime stop")
    return {
        "phase": "verified",
        "runtime_id": runtime["runtime_id"],
        "container_id": marker["container_id"],
        "generation": runtime["generation"],
        "session_id": session["session_id"],
        "session_runtime_generation": session["runtime_generation"],
        "observer_runtime_count": len(observer_state.get("runtimes") or {}),
        "api_verified": True,
        "backend_restart_recovered": True,
        "final_runtime_status": stopped["runtime"]["status"],
        "final_session_status": detached["status"],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Runtime Engine Docker restart E2E")
    parser.add_argument("phase", choices=("prepare", "verify"))
    parser.add_argument("--project-path", required=True)
    parser.add_argument("--api-base", default="http://127.0.0.1:5000")
    args = parser.parse_args()

    result = (
        _prepare(args.project_path)
        if args.phase == "prepare"
        else _verify(args.project_path, args.api_base)
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
