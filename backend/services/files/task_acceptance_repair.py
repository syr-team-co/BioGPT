"""Bounded, audited repairs of an exited Run's private output files only.

The model proposes text; File Service owns paths, preconditions and backups.
No finalized result, input, other Run or previously published artifact is writable.
"""

import io

from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict, fingerprint, now

from .task_completion_service import _run_path

REPAIR_ACTOR = Actor("system", "mapcore-file-service")


def _current(service, conn, action_id, run_id):
    task = service.tasks._record(conn, action_id)
    run = service.store._entity(conn, service.project_id, "execution_run", action_id + ":" + run_id)
    contract = service.store._entity(
        conn, service.project_id, "execution_contract", action_id + ":" + run_id
    )
    if (
        not run
        or not contract
        or task["payload"].get("execution_run_id") != run_id
        or run["payload"].get("runtime_active")
        or run["payload"]["status"] != "reviewing"
        or run["payload"].get("publication_completed")
        or run["payload"].get("pending_review")
    ):
        raise MapCoreConflict("Only the current exited Run's unpublished workspace can be repaired")
    return contract["payload"]


def repair_outputs(service, action_id, run_id, files, *, expected):
    if not isinstance(files, list) or not 1 <= len(files) <= 5:
        raise ValueError("Provide 1-5 small text repairs")
    fs = service._filesystem()
    snapshots = {item["path"]: item for item in expected}
    with fs.runner_lock("acceptance_repair_" + run_id):
        with service.store.read_snapshot() as conn:
            contract = _current(service, conn, action_id, run_id)
        root = contract["output_dir"]
        prepared = []
        for item in files:
            if (
                not isinstance(item, dict)
                or not isinstance(item.get("content"), str)
                or len(item["content"]) > 200_000
            ):
                raise ValueError("Repairs must contain bounded complete text")
            path = _run_path(item.get("path"), fs.root, root)
            target = fs.path(path, internal=bool(contract.get("publication")))
            before = fs.manifest(path, internal=True)[0] if target.exists() else None
            expected_file = snapshots.get(path)
            if (
                before
                and (
                    before.get("directory")
                    or not expected_file
                    or any(before.get(k) != expected_file.get(k) for k in ("bytes", "sha256"))
                )
                or expected_file
                and not before
            ):
                raise MapCoreConflict("Output changed since acceptance inspection: " + path)
            if any(entry[0] == path for entry in prepared):
                raise ValueError("Duplicate repair path")
            prepared.append((path, item["content"].encode("utf-8"), before))
        written = []
        for path, content, before in prepared:
            key = (
                "macceptrepair_"
                + fingerprint(
                    [service.project_id, action_id, run_id, path, content.decode("utf-8")]
                )[:36]
            )
            incoming = f".biolab/mapcore/acceptance/{key}/incoming"
            backup = f".biolab/mapcore/acceptance/{key}/before" if before else ""
            after = fs.stage_stream(incoming, io.BytesIO(content))
            data = dict(
                operation_id=key,
                operation="acceptance_repair",
                source=path,
                destination=path,
                incoming=incoming,
                backup=backup,
                before=before,
                after=after,
                status="ready",
                origin="task_acceptance",
                requested_by=REPAIR_ACTOR.__dict__,
                execution_run_id=run_id,
                related_task_ids=[action_id],
                entry_count=1,
                bytes=after["bytes"],
                affected_artifact_ids=[],
                created_at=now(),
            )
            with service.store.transaction(service.project_id) as tx:
                _current(service, tx.conn, action_id, run_id)
                service._save(tx, None, data, "file.acceptance_repair_prepared", REPAIR_ACTOR)
            try:
                if before:
                    actual = fs.manifest(path, internal=True)[0]
                    if any(
                        actual.get(k) != before.get(k)
                        for k in ("bytes", "sha256", "inode", "mtime_ns")
                    ):
                        raise MapCoreConflict("Output changed before repair")
                    fs.move_no_replace(path, backup)
                fs.move_no_replace(incoming, path)
                actual = fs.manifest(path, internal=True)[0]
                if any(actual.get(k) != after.get(k) for k in ("bytes", "sha256")):
                    raise MapCoreConflict("Repaired output changed during verification")
                with service.store.transaction(service.project_id) as tx:
                    _current(service, tx.conn, action_id, run_id)
                    row = service._record(tx.conn, key)
                    service._save(
                        tx,
                        row,
                        {**data, "status": "completed", "completed_at": now()},
                        "file.change_applied",
                        REPAIR_ACTOR,
                    )
            except Exception:
                # Only private Run files may have changed. Keep the backup and
                # journal for inspection; a failed gate never publishes them.
                with service.store.transaction(service.project_id) as tx:
                    row = service._record(tx.conn, key)
                    service._save(
                        tx,
                        row,
                        {**data, "status": "recovery_required"},
                        "file.recovery_required",
                        REPAIR_ACTOR,
                    )
                raise
            written.append(path)
        return written
