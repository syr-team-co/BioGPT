from __future__ import annotations

import argparse
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen

from backend.services.session.session_engine import SessionEngine


def _prepare(engine: SessionEngine, project_path: str, project_id: str) -> dict:
    Path(project_path).mkdir(parents=True, exist_ok=True)
    opened = engine.ensure_project_session(
        project_path,
        project_id=project_id,
        actor_id="docker-smoke",
    )
    checkpoint = engine.create_checkpoint(
        project_path,
        opened["session_id"],
        expected_version=1,
        kind="docker_smoke",
        reason="Verify durable Session recovery across a backend restart",
        snapshot={"phase": "before_restart", "position": 7},
        actor_id="docker-smoke",
        idempotency_key=f"docker-smoke:{project_id}:checkpoint",
        checkpoint_id=f"scp_{project_id.replace('prj_', '')}",
    )
    attached = engine.attach_runtime(
        project_path,
        opened["session_id"],
        expected_version=checkpoint["session"]["session_version"],
        runtime_handle={
            "runtime_kind": "specialist_execution",
            "execution_session_id": f"exec_{project_id.replace('prj_', '')}",
            "state": "running",
        },
        actor_id="runtime-engine",
        idempotency_key=f"docker-smoke:{project_id}:attach",
    )
    detached = engine.detach_runtime(
        project_path,
        opened["session_id"],
        expected_version=attached["session_version"],
        expected_runtime_generation=attached["runtime_generation"],
        actor_id="runtime-engine",
        idempotency_key=f"docker-smoke:{project_id}:detach",
        reason="Simulated runtime interruption",
    )
    assert detached["status"] == "suspended"
    assert detached["runtime_handle"] is None
    return {
        "phase": "prepared",
        "session_id": detached["session_id"],
        "session_version": detached["session_version"],
        "runtime_generation": detached["runtime_generation"],
        "checkpoint_id": detached["active_checkpoint_id"],
        "event_count": engine.store.state(project_path)["event_count"],
    }


def _verify_api(api_base: str, project_path: str, session_id: str) -> dict:
    query = urlencode({"project_path": project_path})
    url = f"{api_base.rstrip('/')}/api/session/sessions/{session_id}?{query}"
    with urlopen(url, timeout=10) as response:  # noqa: S310 - caller selects local API
        payload = json.load(response)
    assert int(payload.get("code") or 0) == 200
    return dict(payload.get("data") or {})


def _verify(
    engine: SessionEngine,
    project_path: str,
    project_id: str,
    *,
    api_base: str,
    replay_projection: bool,
) -> dict:
    session_id = engine.project_session_id(project_path, project_id)
    session = engine.get(project_path, session_id)
    checkpoints = engine.checkpoints(project_path, session_id)
    events = engine.store.events(project_path, session_id)
    assert session["status"] == "suspended"
    assert int(session["session_version"]) == 4
    assert int(session["runtime_generation"]) == 1
    assert session["runtime_handle"] is None
    assert len(checkpoints) == 1
    assert checkpoints[0]["snapshot"]["position"] == 7
    assert [row["event_type"] for row in events] == [
        "session.opened",
        "session.checkpoint.created",
        "session.runtime.attached",
        "session.runtime.detached",
    ]

    api_session = _verify_api(api_base, project_path, session_id) if api_base else {}
    if api_session:
        assert api_session["session_id"] == session_id
        assert api_session["session_version"] == session["session_version"]

    replayed = False
    if replay_projection:
        state_path = engine.store.state_file(project_path)
        backup_path = state_path.with_name("state.before-replay.json")
        if backup_path.exists():
            raise RuntimeError(f"Replay backup already exists: {backup_path}")
        state_path.replace(backup_path)
        recovered = engine.get(project_path, session_id)
        assert recovered == session
        assert state_path.exists()
        replayed = True

    return {
        "phase": "verified",
        "session_id": session_id,
        "session_version": session["session_version"],
        "runtime_generation": session["runtime_generation"],
        "checkpoint_count": len(checkpoints),
        "event_count": len(events),
        "api_verified": bool(api_session),
        "projection_replayed": replayed,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Session Engine Docker restart smoke test")
    parser.add_argument("phase", choices=("prepare", "verify"))
    parser.add_argument("--project-path", required=True)
    parser.add_argument("--project-id", required=True)
    parser.add_argument("--api-base", default="")
    parser.add_argument("--replay-projection", action="store_true")
    args = parser.parse_args()

    engine = SessionEngine()
    if args.phase == "prepare":
        result = _prepare(engine, args.project_path, args.project_id)
    else:
        result = _verify(
            engine,
            args.project_path,
            args.project_id,
            api_base=args.api_base,
            replay_projection=args.replay_projection,
        )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
