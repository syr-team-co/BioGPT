"""Read-only legacy inventory and an explicitly staged HiRes import.

Never infer completion from portable task_card.json or output file existence.
Never switch live readers/writers by copying a snapshot. Cutover requires the
Session, Task Bundle, goal and file mutation adapters to be migrated together.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from sqlalchemy import insert, update

from . import schema as db
from .events import Actor
from .store import HiResStore, MapCoreConflict, fingerprint, now

PATTERNS = (
    "state/state.json",
    "plan.json",
    "task_sequence.json",
    "project_service/project.json",
    "observer/state.json",
    "execution_sessions/*/session.json",
    "sessions/execution/*/session.json",
    "task_bundles/*/state.json",
    "task_bundles/*/runs/*.json",
    "task_bundles/*/contracts/*.json",
    "task_bundles/*/planning/*.json",
    "session_engine/project_file_ops/locations.json",
    "gateway/project_identity.json",
    "session_engine/chat_runs/*.json",
    "session_engine/chat_tool_progress/*/*.json",
    "sessions/worker_chat/*.jsonl",
)


def _files(root: Path):
    control = root / ".biolab"
    found = set()
    if control.is_symlink():
        raise ValueError("Project control directory cannot be a symbolic link")
    for pattern in PATTERNS:
        for path in control.glob(pattern):
            if not path.is_file():
                continue
            for parent in (path, *path.parents):
                if parent == root:
                    break
                if parent.is_symlink():
                    raise ValueError("Migration source cannot contain symbolic links")
            found.add(path)
    return sorted(found)


def _read(path):
    if path.stat().st_size > 128 * 1024 * 1024:
        raise ValueError("Legacy metadata is too large for an in-memory import")
    raw = path.read_bytes()
    payload = json.loads(raw.decode("utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError(f"Legacy metadata must be a JSON object: {path.name}")
    return payload, hashlib.sha256(raw).hexdigest()


def inventory(project_path: str) -> dict:
    supplied = Path(project_path).expanduser()
    if supplied.is_symlink():
        raise ValueError("Migration project root cannot be a symbolic link")
    root = supplied.resolve()
    if not root.is_dir() or not (root / ".biolab").is_dir():
        raise ValueError("An existing project with .biolab metadata is required")
    sources, documents = {}, {}
    source_paths = _files(root)
    for path in source_paths:
        relative = path.relative_to(root).as_posix()
        if path.suffix == '.jsonl':
            # Chat transcripts remain in their existing Session archive. Include
            # their exact bytes in the verified backup without promoting prose
            # to task authority or reparsing large transcripts into memory.
            sources[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
            continue
        payload, digest = _read(path)
        sources[relative] = digest
        documents[relative] = payload
    observer = documents.get(".biolab/observer/state.json", {})
    project = documents.get(".biolab/project_service/project.json", {})
    gateway = documents.get('.biolab/gateway/project_identity.json', {})
    identities = {str(v) for v in (project.get('project_id'), observer.get('project_id'), gateway.get('project_id')) if v}
    if len(identities) > 1:
        raise MapCoreConflict('Project identity differs between Gateway, Project and Observer records')
    project_id = next(iter(identities), None)
    if not project_id:
        normalized = str(root).replace('\\', '/').rstrip('/').lower()
        project_id = 'prj_' + hashlib.sha256(normalized.encode()).hexdigest()[:16]
    records = {}
    warnings = []
    scopes = {}
    for source, run in documents.items():
        if '/session_engine/chat_runs/' not in source:
            continue
        if run.get('status') in {'queued', 'running', 'aborting'}:
            warnings.append(f"{run.get('run_id')}: active Chat Run; stop it before cutover")
        scope = ('roster:' + str(run['roster_entry_id']) if run.get('roster_entry_id')
                 else 'worker:' + str(run.get('worker_id') or 0))
        scopes[hashlib.sha256(scope.encode()).hexdigest()[:32]] = scope

    def add(kind, key, payload, *, owner="", display="", deleted=False, source=""):
        if not key:
            raise ValueError(f"Missing {kind} identity in migration source")
        row = {
            "entity_type": kind,
            "entity_id": str(key),
            "payload": deepcopy(payload),
            "owner_id": str(owner or ""),
            "display_id": str(display or ""),
            "deleted": bool(deleted),
            "source": source,
        }
        previous = records.get((kind, str(key)))
        if previous and previous["payload"] != row["payload"]:
            raise ValueError(f"Conflicting legacy {kind} records for {key}")
        records[kind, str(key)] = row

    overall = (observer.get("project") or {}).get("project_map") or {}
    workspace = documents.get(".biolab/state/state.json", {})
    canvas = ((workspace.get("documents") or {}).get("plan") or {}).get("payload")
    canvas = canvas if isinstance(canvas, dict) else documents.get(".biolab/plan.json", {})
    if canvas:
        from .views import presentation

        add(
            "workspace_view",
            "canvas",
            {
                **presentation(canvas),
                "project_metadata": {
                    k: project[k]
                    for k in (
                        "description",
                        "tags",
                        "domain_pack",
                        "service_scenario",
                        "constraints",
                    )
                    if k in project
                },
            },
            source=".biolab/state/state.json" if workspace else ".biolab/plan.json",
        )
    if not overall.get("direction"):
        objective = (observer.get("project") or {}).get("objective")
        if isinstance(objective, dict):
            objective = objective.get("text") or objective.get("objective")
        overall = {**overall, "direction": str(objective or "")}
    add("project_goal", "overall", overall, source=".biolab/observer/state.json")
    for index, aim in enumerate(overall.get("milestones") or []):
        aim_id = aim.get("milestone_id") or aim.get("id")
        if not aim_id:
            raise ValueError("Legacy project aim has no stable identity")
        add(
            "aim",
            f"project:{aim_id}",
            aim,
            display=f"{index:05d}",
            source=".biolab/observer/state.json",
        )
    for owner, specialist in (observer.get("specialists") or {}).items():
        goal = specialist.get("project_map") or {}
        add("specialist_goal", owner, goal, owner=owner, source=".biolab/observer/state.json")
        for index, aim in enumerate(goal.get("milestones") or []):
            aim_id = aim.get("milestone_id") or aim.get("id")
            if not aim_id:
                raise ValueError("Legacy aim has no stable identity")
            add(
                "aim",
                f"{owner}:{aim_id}",
                aim,
                owner=owner,
                display=f"{index:05d}",
                source=".biolab/observer/state.json",
            )

    bundle_states = {}
    for source, payload in documents.items():
        parts = Path(source).parts
        if len(parts) == 4 and parts[1] == "task_bundles" and parts[-1] == "state.json":
            action_id = payload.get("action_id") or parts[2]
            bundle_states[action_id] = payload
            add(
                "task_bundle",
                action_id,
                payload,
                owner=payload.get("specialist_instance_id"),
                display=payload.get("task_no"),
                deleted=payload.get("deleted"),
                source=source,
            )

    task_rows = {}
    for source, session in documents.items():
        if not source.endswith("/session.json"):
            continue
        session_id = session.get("session_id")
        if not session_id:
            raise ValueError("Execution Session has no stable identity")
        owner = session.get("specialist_instance_id") or ""
        scope = ('roster:' + str(session['metadata']['roster_entry_id'])
                 if (session.get('metadata') or {}).get('roster_entry_id')
                 else 'worker:' + str(session.get('worker_id') or 0))
        scopes[hashlib.sha256(scope.encode()).hexdigest()[:32]] = scope
        add(
            "execution_session",
            session_id,
            {k: v for k, v in session.items() if k not in {"actions", "current_action"}},
            owner=owner,
            source=source,
        )
        actions = {
            a["action_id"]: a
            for a in session.get("actions") or []
            if isinstance(a, dict) and a.get("action_id")
        }
        current = session.get("current_action")
        if isinstance(current, dict) and current.get("action_id"):
            actions.setdefault(current["action_id"], current)
        for action_id, action in actions.items():
            value = {
                **deepcopy(action),
                "execution_session_id": session_id,
                "specialist_instance_id": owner,
                "worker_id": session.get("worker_id"),
                "worker_name": (session.get("metadata") or {}).get("worker_name")
                or session.get("worker_name"),
                "worker_type": session.get("worker_type"),
            }
            previous = task_rows.get(action_id)
            if previous and previous != value:
                raise ValueError(f"Task {action_id} has conflicting authoritative Session records")
            task_rows[action_id] = value
            state = bundle_states.get(action_id, {})
            add(
                "task",
                action_id,
                value,
                owner=owner,
                display=action.get("task_no"),
                deleted=state.get("deleted") or action.get("deleted"),
                source=source,
            )
            if action.get("status") in {
                "running",
                "reviewing",
                "confirmed",
                "queued",
                "queued_resources",
                "paused",
                "pausing",
                "stopping",
                "cancelling",
            } or action.get('runtime_active'):
                warnings.append(
                    f"{action.get('task_no') or action_id}: active execution; live cutover is prohibited"
                )

    # Import server-owned receipts and proposals. Portable output cards are
    # intentionally not scanned and cannot forge authorization or completion.
    for source, payload in documents.items():
        parts = Path(source).parts
        if len(parts) != 5 or parts[1] != "task_bundles":
            continue
        action_id, section = parts[2], parts[3]
        kind = {
            "runs": "execution_run",
            "contracts": "execution_contract",
            "planning": "task_proposal",
        }.get(section)
        if not kind:
            continue
        key = f"{action_id}:{Path(parts[4]).stem}"
        owner = (task_rows.get(action_id) or bundle_states.get(action_id) or {}).get(
            "specialist_instance_id", ""
        )
        add(kind, key, payload, owner=owner, source=source)
    for action_id, state in bundle_states.items():
        if action_id not in task_rows and not state.get("deleted"):
            warnings.append(
                f"{action_id}: bundle has no authoritative Session action; not promoted to a live task"
            )
        if state.get("plan"):
            add(
                "task_plan",
                f"{action_id}:{state.get('plan_version') or 1}",
                {
                    "action_id": action_id,
                    "plan": state["plan"],
                    "plan_hash": state.get("plan_hash"),
                },
                owner=state.get("specialist_instance_id"),
                source=f".biolab/task_bundles/{action_id}/state.json",
            )
        for run in state.get("runs") or []:
            run_id = run.get("execution_run_id")
            if run_id and ("execution_run", f"{action_id}:{run_id}") not in records:
                add(
                    "execution_run",
                    f"{action_id}:{run_id}",
                    run,
                    owner=state.get("specialist_instance_id"),
                )

    # Canonical references are constructed from the already imported trusted
    # metadata, without promoting a portable card or inventing completion.
    from backend.services.files.task_bundle_service import plan_from

    for action_id, action in task_rows.items():
        state = bundle_states.get(action_id, {})
        plan_version = int(action.get("plan_version") or state.get("plan_version") or 1)
        plan_id = f'{action_id}:{state.get("plan_version") or plan_version}'
        if ("task_plan", plan_id) not in records:
            add(
                "task_plan",
                plan_id,
                {"action_id": action_id, "plan": plan_from(action)},
                owner=action.get("specialist_instance_id"),
            )
        value = records["task", action_id]["payload"]
        value.update(
            plan_ref={"entity_id": plan_id, "revision": 1},
            plan_version=plan_version,
            task_root_dir=action.get("task_root_dir")
            or state.get("root_dir")
            or action.get("output_dir"),
            delivery_version=int(
                action.get("delivery_version") or state.get("delivery_version") or 1
            ),
            planning_run_id=action.get("planning_run_id") or state.get("planning_run_id"),
        )
    for (kind, key), row in records.items():
        if kind == "execution_run":
            aid, rid = key.split(":", 1)
            row["payload"].setdefault("action_id", aid)
            row["payload"].setdefault("execution_run_id", rid)
            row["payload"].setdefault("attempt_no", row["payload"].get("run_number") or 1)

    session_state = []
    for source, value in documents.items():
        if '/session_engine/chat_tool_progress/' not in source:
            continue
        parts = Path(source).parts
        scope = scopes.get(parts[-2])
        if not scope:
            continue  # Exact legacy archive retained, never assign another user's scope.
        key = Path(source).stem
        if key == 'latest':
            key = 'latest_progress'
        session_state.append({'scope': scope, 'key': key, 'payload': value})

    # Resolve repeated path-only output lists to existing stable artifact IDs.
    # Run identity is part of the match: two runs may legitimately reuse a path.
    aliases, aliases_by_path, path_runs = {}, {}, {}

    def register_alias(key, action_id, run_id, path):
        if key and action_id and path:
            normalized = str(path).replace("\\", "/").removeprefix("/workspace/project_data/")
            aliases.setdefault((action_id, run_id or "", normalized), set()).add(key)
            aliases_by_path.setdefault((action_id, normalized), set()).add(key)

    for (kind, key), item in records.items():
        if kind not in {"task", "execution_run"}:
            continue
        payload = item["payload"]
        for ref in [
            *(payload.get("actual_output_refs") or []),
            *(payload.get("planned_output_refs") or []),
            *(payload.get("output_files") or []),
        ]:
            if isinstance(ref, str):
                ref = {"path": ref}
            if isinstance(ref, dict):
                action_id = payload.get("action_id") or key.split(":", 1)[0]
                run_id = ref.get("producer_execution_run_id") or payload.get("execution_run_id")
                normalized = (
                    str(ref.get("path") or "")
                    .replace("\\", "/")
                    .removeprefix("/workspace/project_data/")
                )
                if run_id and normalized:
                    path_runs.setdefault((action_id, normalized), set()).add(run_id)
                register_alias(
                    ref.get("artifact_id"),
                    action_id,
                    run_id,
                    ref.get("path"),
                )
    location_source = ".biolab/session_engine/project_file_ops/locations.json"
    locations = documents.get(location_source, {}).get("artifacts", {})
    for key, value in locations.items():
        for path in [value.get("path"), value.get("original_path"), *(value.get("aliases") or [])]:
            register_alias(
                key, value.get("producer_action_id"), value.get("producer_execution_run_id"), path
            )

    artifact_priorities = {}

    def artifact(ref, *, action_id, run_id="", source="", priority=0):
        if not ref.get("path"):
            return
        run_id = ref.get("producer_execution_run_id") or run_id
        path = str(ref["path"]).replace("\\", "/").removeprefix("/workspace/project_data/")
        candidates = aliases.get((action_id, run_id, path), set())
        if not candidates and len(path_runs.get((action_id, path), set())) <= 1:
            # A location index may lack a historical run ID; only resolve if
            # exactly one artifact in this action can own this path.
            candidates = (
                aliases.get((action_id, "", path), set())
                if run_id
                else aliases_by_path.get((action_id, path), set())
            )
        key = ref.get("artifact_id") or (next(iter(candidates)) if len(candidates) == 1 else None)
        key = key or "art_" + fingerprint([action_id, run_id, path])[:24]
        value = {
            **ref,
            "artifact_id": key,
            "producer_action_id": action_id,
            "producer_execution_run_id": run_id,
        }
        # The same artifact may be repeated in a bundle index. Keep the record
        # with most metadata; do not turn planned availability into verified.
        previous = records.get(("artifact", key))
        if previous:
            value = (
                {**value, **previous["payload"]}
                if artifact_priorities[key] > priority
                else {**previous["payload"], **value}
            )
            records.pop(("artifact", key))
        artifact_priorities[key] = max(priority, artifact_priorities.get(key, priority))
        add(
            "artifact",
            key,
            value,
            owner=(task_rows.get(action_id) or {}).get("specialist_instance_id"),
            source=source,
        )

    for kind, key in list(records):
        if kind not in {"task", "execution_run"}:
            continue
        item = records[kind, key]
        action = item["payload"]
        action_id = action.get("action_id") or key.split(":", 1)[0]
        run_id = action.get("execution_run_id") or ""
        for ref in action.get("planned_output_refs") or []:
            if isinstance(ref, dict):
                artifact(
                    {"availability": "planned", **ref},
                    action_id=action_id,
                    run_id=run_id,
                    source=item["source"],
                    priority=10,
                )
        for ref in action.get("actual_output_refs") or []:
            if isinstance(ref, dict):
                artifact(
                    ref, action_id=action_id, run_id=run_id, source=item["source"], priority=30
                )
        # Preserve historical output paths as recorded, not as proof of existence.
        for raw in action.get("output_files") or []:
            ref = raw if isinstance(raw, dict) else {"path": str(raw)}
            artifact(
                {"availability": "recorded", **ref},
                action_id=action_id,
                run_id=run_id,
                source=item["source"],
                priority=20,
            )

    for key, value in locations.items():
        previous = records.pop(("artifact", key), None)
        merged = {**(previous or {}).get("payload", {}), **value, "artifact_id": key}
        add(
            "artifact",
            key,
            merged,
            owner=(previous or {}).get("owner_id", ""),
            source=location_source,
        )

    for action_id, action in task_rows.items():
        state = bundle_states.get(action_id, {})
        refs = list(action.get("input_refs") or [])
        refs += [{"producer_action_id": producer} for producer in action.get("dependencies") or []]
        refs += [
            {"producer_action_id": producer, "baseline": True}
            for producer in (state.get("graph_baseline") or {}).get("dependencies") or []
        ]
        for ref in refs:
            if not isinstance(ref, dict):
                continue
            producer = ref.get("producer_action_id")
            if not producer or producer == action_id:
                continue
            if producer not in task_rows:
                warnings.append(
                    f"{action_id}: unresolved producer {producer}; source reference retained, no invented edge"
                )
                continue
            edge = {
                "producer_id": producer,
                "consumer_id": action_id,
                "artifact_id": ref.get("artifact_id") or "",
                "producer_run_id": ref.get("producer_execution_run_id") or "",
                "consumer_run_id": action.get("execution_run_id") or "",
                "baseline": bool(ref.get("baseline")),
                "input_ref": ref,
            }
            add(
                "dependency",
                "edge_" + fingerprint(edge)[:32],
                edge,
                owner=action.get("specialist_instance_id"),
            )

    # Detect replacements or new metadata committed while taking the snapshot.
    if _files(root) != source_paths:
        raise MapCoreConflict("Legacy metadata changed while taking the snapshot; retry")
    for path in source_paths:
        if (
            hashlib.sha256(path.read_bytes()).hexdigest()
            != sources[path.relative_to(root).as_posix()]
        ):
            raise MapCoreConflict("Legacy metadata changed while taking the snapshot; retry")
    ordered = sorted(
        records.values(),
        key=lambda r: (r["entity_type"] == "dependency", r["entity_type"], r["entity_id"]),
    )
    return {
        "schema": "mapcore.legacy-inventory.v1",
        "next_task_number": max(
            1,
            int(documents.get(".biolab/task_sequence.json", {}).get("next_number") or 1),
            1
            + max(
                [
                    0,
                    *(
                        int(r["display_id"][1:])
                        for r in ordered
                        if r["entity_type"] in {"task", "task_bundle"}
                        and r["display_id"].startswith("T")
                        and r["display_id"][1:].isdigit()
                    ),
                ]
            ),
        ),
        "project_id": str(project_id),
        "name": str(project.get("name") or root.name),
        "source_path": str(root),
        "source_files": sources,
        "source_fingerprint": fingerprint(sources),
        "records": ordered,
        "session_state": session_state,
        "counts": dict(Counter(r["entity_type"] for r in ordered)),
        "warnings": list(dict.fromkeys(warnings)),
        "authority": "legacy",
        "cutover_ready": False,
    }


def stage_import(store: HiResStore, snapshot: dict) -> dict:
    """Import to a staging project. Do not change the live project's authority."""
    project_id = snapshot["project_id"]
    # Validate the source again immediately before import; this is still only a
    # staging snapshot, not a claim of an atomic cross-filesystem cutover.
    fresh = inventory(snapshot["source_path"])
    if fresh["source_fingerprint"] != snapshot["source_fingerprint"]:
        raise MapCoreConflict("Legacy source changed since inventory; take a new snapshot")
    if fingerprint(fresh) != fingerprint(snapshot):
        raise MapCoreConflict("Inventory payload differs from its trusted source")
    store.create_project(project_id, name=snapshot["name"], source_path=snapshot["source_path"])
    with store.transaction(project_id) as tx:
        project = store._project(tx.conn, project_id)
        if project["authority"] != "staged":
            raise MapCoreConflict("Cannot import legacy files over a live MapCore project")
        previous = project["migration"]
        if previous:
            if previous.get("source_fingerprint") == snapshot["source_fingerprint"]:
                return {**previous, "already_imported": True, "authority": "staged"}
            raise MapCoreConflict(
                "Staged source has changed; do not overwrite a prior import implicitly"
            )
        actor = Actor("system", "mapcore-migration")
        operation_id = "import_" + snapshot["source_fingerprint"][:32]
        for record in snapshot["records"]:
            tx.put(
                record["entity_type"],
                record["entity_id"],
                record["payload"],
                expected_revision=0,
                actor=actor,
                event_type="entity.imported",
                operation_id=operation_id,
                idempotency_key=operation_id
                + ":"
                + fingerprint([record["entity_type"], record["entity_id"]]),
                owner_id=record["owner_id"],
                display_id=record["display_id"],
                deleted=record["deleted"],
                details_ref={"legacy_source": record["source"]},
            )
        for state in snapshot.get('session_state', []):
            tx.conn.execute(insert(db.session_state).values(
                project_id=project_id, scope=state['scope'], key=state['key'],
                payload=state['payload'], updated_at=now()))
        result = {
            "next_task_number": snapshot["next_task_number"],
            "source_fingerprint": snapshot["source_fingerprint"],
            "source_files": snapshot["source_files"],
            "counts": snapshot["counts"],
            "warnings": snapshot["warnings"],
            "imported_at": now(),
            "authority": "staged",
            "cutover_ready": False,
            "note": "Legacy files are untouched. This is not a live authority switch.",
        }
        tx.conn.execute(
            insert(db.task_counters).values(
                project_id=project_id, next_number=snapshot["next_task_number"]
            )
        )
        tx.conn.execute(
            update(db.projects)
            .where(db.projects.c.project_id == project_id)
            .values(migration=result)
        )
        return result
