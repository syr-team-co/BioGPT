"""Explicit recovery of verified outputs, without changing a frozen Run contract."""
from copy import deepcopy

from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.file_leases import assert_files_idle, assert_runtime_idle
from backend.services.mapcore.store import MapCoreConflict, fingerprint, now
from .task_publication_scope import capture_baseline, check_target, protected_paths
from .task_unit_publication import same, stamp


def _state(service, conn, aid, rid):
    task = service.tasks._record(conn, aid)
    run = service.store._entity(conn, service.project_id, "execution_run", aid + ":" + rid)
    contract = service.store._entity(conn, service.project_id, "execution_contract", aid + ":" + rid)
    data = (run or {}).get("payload", {})
    if (not contract or not contract["payload"].get("publication")
            or task["payload"].get("execution_run_id") != rid or data.get("runtime_active")
            or data.get("status") not in {"needs_attention", "reviewing"}
            or data.get("outputs_discarded") or data.get("publication_completed")
            or data.get("pending_review", {}).get("goal_status") != "met"):
        raise MapCoreConflict("Recovery requires this task's current, exited Run with verified unpublished outputs")
    key = "mpublish_" + fingerprint([service.project_id, aid, rid])[:40]
    if service.store._entity(conn, service.project_id, "file_operation", key):
        raise MapCoreConflict("Publication already has a journal; resume that exact file operation")
    return task, run, contract


def preview(service, aid, rid):
    fs = service._filesystem()
    with service.store.read_snapshot() as conn:
        task, run, contract = _state(service, conn, aid, rid)
        original = contract["payload"]
        policy = deepcopy(original["publication"])
        protected = protected_paths(service.store, conn, service.project_id, aid, policy["unit_root"])
        assert_files_idle(conn, service.project_id, [policy["unit_root"]])
        assert_runtime_idle(service.store, conn, service.project_id, [policy["unit_root"]])
        artifacts = [service.store._entity(conn, service.project_id, "artifact", key)
                     for key in run["payload"]["pending_review"]["artifact_ids"]]
    # A separate human authorization records the current target state. Never
    # manufacture a historical baseline or silently amend the original contract.
    policy.update(mode="task_scope", baseline=capture_baseline(fs, policy, protected), before={})
    outputs, changes = [], []
    for row in artifacts:
        data = (row or {}).get("payload", {})
        source = data.get("path", "")
        if (not row or row["deleted"] or data.get("availability") != "available"
                or data.get("producer_action_id") != aid or data.get("producer_execution_run_id") != rid
                or not source.startswith(original["output_dir"] + "/")):
            raise MapCoreConflict("Recovery requires verified artifacts from this exact Run")
        actual = stamp(fs, source)
        if not same(actual, data):
            raise MapCoreConflict("Saved output changed; publication recovery cannot use it: " + source)
        target = policy["destination"] + source[len(original["output_dir"]):]
        check_target(policy, target, protected)
        before = stamp(fs, target)
        outputs.append({"artifact_id": row["entity_id"], "revision": row["revision"], "stamp": actual})
        changes.append({"path": target, "kind": "replaced" if before else "created", "before": before})
    if not outputs:
        raise MapCoreConflict("No verified outputs are available to recover")
    for target in policy["remove"]:
        check_target(policy, target, protected)
        before = stamp(fs, target)
        if before is None:
            raise MapCoreConflict("Recovery removal target is missing: " + target)
        policy["before"][target] = before
        changes.append({"path": target, "kind": "removed", "before": before})
    snapshot = {"action_id": aid, "execution_run_id": rid, "task_revision": task["revision"],
                "run_revision": run["revision"], "contract_hash": original["approval_hash"],
                "policy": policy, "outputs": outputs, "changes": changes}
    return {"snapshot": snapshot, "approval_hash": fingerprint(snapshot), "file_count": len(outputs), "changes": changes}


def recover(service, aid, rid, *, actor, approval_hash):
    if actor.kind != "human":
        raise ValueError("Publication recovery requires the human task adapter")
    if not isinstance(approval_hash, str) or not approval_hash:
        raise ValueError("A current publication recovery preview hash is required")
    with service.store.read_snapshot() as conn:
        row = service.store._entity(conn, service.project_id, "execution_run", aid + ":" + rid)
        saved = (row or {}).get("payload", {}).get("publication_recovery", {})
        if saved and saved.get("approval_hash") == approval_hash:
            return {"ok": True, "action_id": aid, "execution_run_id": rid, "status": row["payload"]["status"]}
    proposed = preview(service, aid, rid)
    if proposed["approval_hash"] != approval_hash:
        raise MapCoreConflict("Run or target files changed; read a fresh publication recovery preview")
    snapshot = proposed["snapshot"]
    with service.store.transaction(service.project_id) as tx:
        task, run, contract = _state(service, tx.conn, aid, rid)
        if task["revision"] != snapshot["task_revision"] or run["revision"] != snapshot["run_revision"]:
            raise MapCoreConflict("Task advanced during publication recovery")
        assert_files_idle(tx.conn, service.project_id, [snapshot["policy"]["unit_root"]])
        assert_runtime_idle(service.store, tx.conn, service.project_id, [snapshot["policy"]["unit_root"]])
        authorization = {**snapshot, "approval_hash": approval_hash, "authorized_by": actor.actor_id, "created_at": now()}
        data = {**run["payload"], "publication_recovery": authorization, "status": "reviewing",
                "publication_status": "ready", "publication_error": "", "error": "",
                "summary": run["payload"]["pending_review"]["conclusion"]}
        return ExecutionCommands(service.store, service.project_id)._save(
            tx, task, run, data, actor=actor, operation="publication-recovery:" + rid + ":" + approval_hash,
            event="execution.publication_recovery_requested")
