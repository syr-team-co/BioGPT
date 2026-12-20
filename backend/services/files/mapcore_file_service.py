"""HiRes-authoritative, recoverable result-file operations (gated cutover).

Preview -> human approval + SQL lease -> durable filesystem rename -> verified
SQL publication. A crash between rename and commit leaves the lease in place;
recovery observes the exact approved manifest at the destination and commits
once. No long filesystem work runs inside a database transaction.

Whole task relocation/recycle and folder/task merge remain fenced until their
plan/root/version transformations have a dedicated command. This service moves
ordinary result files/subfolders, never silently merges task identities.
"""

from __future__ import annotations

from copy import deepcopy

from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.file_leases import (
    LOCKED,
    assert_files_idle,
    assert_runtime_idle,
    assert_verification_epoch,
    overlap,
)
from backend.services.mapcore.planning_dependencies import relative_path
from backend.services.mapcore.store import MapCoreConflict, fingerprint, identity, now
from backend.services.mapcore.task_commands import TaskCommands

from .mapcore_filesystem import ProjectFilesystem

FILE_ACTOR = Actor("system", "mapcore-file-service")


class MapCoreFiles:
    def __init__(self, store, project_id):
        self.store, self.project_id = store, project_id
        self.tasks = TaskCommands(store, project_id)

    def _filesystem(self):
        with self.store.read_snapshot() as conn:
            project = self.tasks._live(conn)
        return ProjectFilesystem(project["source_path"])

    def _rows(self, conn, kind):
        return (
            conn.execute(
                select(db.entities).where(
                    db.entities.c.project_id == self.project_id,
                    db.entities.c.entity_type == kind,
                    db.entities.c.deleted.is_(False),
                )
            )
            .mappings()
            .all()
        )

    def _record(self, conn, operation_id):
        row = self.store._entity(conn, self.project_id, "file_operation", operation_id)
        if not row or row["deleted"]:
            raise ValueError("File operation not found")
        return row

    @staticmethod
    def _receipt(row):
        payload = row["payload"]
        return {
            k: deepcopy(payload.get(k))
            for k in (
                "operation_id",
                "operation",
                "source",
                "destination",
                "status",
                "plan_hash",
                "entry_count",
                "bytes",
                "undo_of",
                "reversed_by",
                "error",
                "affected_artifact_ids",
                "requested_by",
                "origin",
                "backup",
            )
        } | {
            **({"items": [{"source": m['source'], "destination": m['destination']} for m in payload.get('moves', [])[:100]]}
               if payload['operation'] in {'discard_run', 'delete_run', 'discard_version', 'discard_plan', 'discard_results'} else {}),
            "revision": row["revision"],
            "task_change": (
                {
                    k: deepcopy(payload.get("task_change", {}).get(k))
                    for k in ("kind", "action_id", "target_action_id")
                }
                | {
                    "tasks": {
                        aid: {"task_no": row["display_id"], "title": row["payload"].get("title")}
                        for aid, row in payload["task_change"]["tasks"].items()
                    }
                }
                if payload.get("task_change")
                else None
            ),
        }

    def receipt(self, operation_id):
        with self.store.read_snapshot() as conn:
            self.tasks._live(conn)
            return self._receipt(self._record(conn, operation_id))

    def _save(self, tx, row, payload, event, actor):
        revision = (row or {}).get("revision", 0)
        tx.put(
            "file_operation",
            payload["operation_id"],
            payload,
            expected_revision=revision,
            actor=actor,
            event_type=event,
            operation_id=payload["operation_id"],
            idempotency_key=f"{payload['operation_id']}:{revision}:{event}",
            owner_id=payload.get("owner_id", ""),
            related_task_ids=payload.get("related_task_ids", []),
        )
        return self._receipt({"payload": payload, "revision": revision + 1})

    def _boundaries(self, conn, paths, task_change=None):
        # This increment does not reinterpret task roots or portable controls.
        for row in [*self._rows(conn, "task"), *self._rows(conn, "task_bundle")]:
            if task_change and row["entity_id"] in task_change["tasks"]:
                continue
            root = row["payload"].get("task_root_dir") or row["payload"].get("root_dir")
            if root and any(
                root == path or root.startswith(path.rstrip("/") + "/") for path in paths
            ):
                raise ValueError("Whole task folders require the task relocation/recycle command")
        assert_files_idle(conn, self.project_id, paths)
        assert_runtime_idle(self.store, conn, self.project_id, paths)
        if task_change:
            from .mapcore_task_files import validate_task_change

            validate_task_change(self, conn, task_change)

    def _artifacts(self, conn, path):
        return {
            row["entity_id"]: row["revision"]
            for row in self._rows(conn, "artifact")
            if row["payload"].get("availability") != "planned"
            and (
                row["payload"].get("path") == path
                or str(row["payload"].get("path", "")).startswith(path.rstrip("/") + "/")
            )
        }

    def propose(
        self,
        *,
        actor,
        request_id,
        operation,
        path="",
        destination="",
        undo_of="",
        _task_change=None,
    ):
        if actor.kind not in {"human", "specialist"}:
            raise ValueError("A bound Specialist or human must request file changes")
        identity(request_id, "file request_id", 240)
        if operation not in {"move", "trash", "restore"}:
            raise ValueError("Supported file changes are move/rename, trash and restore")
        fs = self._filesystem()
        key = "mfile_" + fingerprint([self.project_id, actor.__dict__, request_id])[:40]
        args = fingerprint([operation, path, destination, undo_of, _task_change])
        with self.store.read_snapshot() as conn:
            old = self.store._entity(conn, self.project_id, "file_operation", key)
            if old:
                if old["payload"]["request_hash"] != args:
                    raise MapCoreConflict("File request already used with different arguments")
                return self._receipt(old)
            previous = self._record(conn, undo_of) if operation == "restore" else None
        if previous:
            prior = previous["payload"]
            if prior["operation"] in {"discard_run", "delete_run", "discard_version", "discard_plan", "discard_results"}:
                raise ValueError("Run discard archives retain history; restore exact files through an explicit task revision")
            if prior["operation"] == "publish":
                raise ValueError("Task Unit publication contains multiple files; restore selected backed-up files with a new reviewed change")
            if prior["status"] != "completed" or prior.get("reversed_by"):
                raise ValueError("Only a completed, unreversed file change may be restored")
            if prior["operation"] == "write":
                from .mapcore_content import prepare_restore
                return prepare_restore(self, prior, actor=actor, request_id=request_id)
            if prior["operation"].startswith('external_'):
                raise ValueError('External changes have no guaranteed backup; restore from an explicit saved version')
            source, destination = prior["destination"], prior["source"]
            internal_source = prior["operation"] == "trash" or actor.kind == 'human'
            if prior.get("task_change"):
                from .mapcore_task_files import restoring_task_change

                _task_change = restoring_task_change(self, prior)
        else:
            source = relative_path(path)
            (fs.ordinary_path if actor.kind == 'human' else fs.path)(source)
            internal_source = actor.kind == 'human'
            destination = (
                f".biolab/mapcore/trash/{key}/content"
                if operation == "trash"
                else relative_path(destination)
            )
        from .windows_folders import guard_write
        guard_write(fs.root, source)
        guard_write(fs.root, destination)
        if operation == 'trash':
            fs.path(destination, internal=True)
        else:
            (fs.ordinary_path if actor.kind == 'human' else fs.path)(destination)
        if overlap(source, destination):
            raise ValueError("Source and destination must be separate paths")
        with self.store.read_snapshot() as conn:
            self._boundaries(conn, [source, destination], _task_change)
        source_missing = (
            bool(_task_change) and not fs.path(source, internal=internal_source).exists()
        )
        if source_missing and operation not in {"trash", "restore"}:
            raise ValueError("Task result folder is missing; reconcile it before moving")
        manifest = (
            []
            if source_missing
            else fs.manifest(source, internal=internal_source, controls=bool(_task_change))
        )
        if previous and manifest != previous["payload"]["manifest"]:
            raise MapCoreConflict(
                "Files changed since the operation; restore cannot overwrite newer work"
            )
        if fs.path(destination, internal=operation == "trash" or actor.kind == 'human').exists():
            raise MapCoreConflict("Destination exists; nothing will be overwritten")
        with self.store.transaction(self.project_id) as tx:
            self.tasks._live(tx.conn)
            old = self.store._entity(tx.conn, self.project_id, "file_operation", key)
            if old:
                if old["payload"]["request_hash"] != args:
                    raise MapCoreConflict("File request already used with different arguments")
                return self._receipt(old)
            self._boundaries(tx.conn, [source, destination], _task_change)
            payload = {
                "operation_id": key,
                "operation": operation,
                "source": source,
                "destination": destination,
                "manifest": manifest,
                "task_change": deepcopy(_task_change),
                "source_missing": source_missing,
                "status": "preview",
                "request_hash": args,
                "owner_id": actor.actor_id if actor.kind == "specialist" else "",
                "requested_by": actor.__dict__,
                "created_at": now(),
                "undo_of": undo_of or None,
                "internal_source": internal_source,
                "internal_destination": operation == "trash" or actor.kind == 'human',
                "artifact_revisions": self._artifacts(tx.conn, source),
                "entry_count": len(manifest),
                "bytes": sum(r.get("bytes", 0) for r in manifest),
            }
            payload["affected_artifact_ids"] = sorted(payload["artifact_revisions"])
            payload["artifact_availability"] = {}
            entries = {r["name"]: r for r in manifest}
            for aid in payload["affected_artifact_ids"]:
                artifact = self.store._entity(tx.conn, self.project_id, "artifact", aid)["payload"]
                suffix = artifact["path"][len(source) :].lstrip("/") or "."
                actual = entries.get(suffix, {})
                verified = bool(artifact.get("sha256")) and (
                    artifact["sha256"] == actual.get("sha256")
                    and artifact.get("bytes") == actual.get("bytes")
                )
                # Location changes are not a backdoor for certifying old or
                # externally modified content as verified output.
                payload["artifact_availability"][aid] = "available" if verified else "unavailable"
            payload["related_task_ids"] = sorted(
                {
                    self.store._entity(tx.conn, self.project_id, "artifact", aid)["payload"].get(
                        "producer_action_id", ""
                    )
                    for aid in payload["affected_artifact_ids"]
                }
                - {""}
            )
            payload["plan_hash"] = fingerprint(payload)
            return self._save(tx, None, payload, "file.change_proposed", actor)

    def approve(self, operation_id, *, actor, expected_revision, plan_hash):
        if actor.kind != "human":
            raise ValueError("File changes require exact human approval, not model consent")
        with self.store.transaction(self.project_id) as tx:
            self.tasks._live(tx.conn)
            row = self._record(tx.conn, operation_id)
            payload = deepcopy(row["payload"])
            if payload["plan_hash"] != plan_hash:
                raise MapCoreConflict("File-change preview changed; reload it")
            if (
                payload["status"] in {*LOCKED, "completed"}
                and payload.get("approved_by") == actor.actor_id
            ):
                return self._receipt(row)
            if row["revision"] != expected_revision or payload["status"] != "preview":
                raise MapCoreConflict("File-change preview is no longer current")
            self._boundaries(
                tx.conn, [payload["source"], payload["destination"]], payload.get("task_change")
            )
            if payload["artifact_revisions"] != self._artifacts(tx.conn, payload["source"]):
                raise MapCoreConflict("Artifact identities changed since preview")
            if payload.get("undo_of"):
                previous = self._record(tx.conn, payload["undo_of"])["payload"]
                if previous["status"] != "completed" or previous.get("reversed_by"):
                    raise MapCoreConflict("The source operation has already been restored")
            payload.update(status="ready", approved_by=actor.actor_id, approved_at=now())
            return self._save(tx, row, payload, "file.change_approved", actor)

    def cancel_unapplied(self, operation_id, *, actor):
        """Release a lease only if no rename occurred, never guess after a crash."""
        if actor.kind != "human":
            raise ValueError("Cancelling a file change requires the human adapter")
        fs = self._filesystem()
        with fs.runner_lock(operation_id):
            with self.store.read_snapshot() as conn:
                row = self._record(conn, operation_id)
                payload = row["payload"]
            if payload["status"] == "cancelled":
                return self._receipt(row)
            if payload["status"] not in {"preview", *LOCKED}:
                raise ValueError("Applied file changes require restore, not cancellation")
            if payload['operation'] == 'write':
                from .mapcore_content import stamp
                if (payload.get('backup') and fs.path(payload['backup'], internal=True).exists()) or stamp(fs, payload['source']) != payload.get('before'):
                    raise MapCoreConflict('Content already changed; inspect recovery before cancelling')
            elif (
                fs.path(payload["destination"], internal=True).exists()
                or (
                    []
                    if payload.get("source_missing")
                    and not fs.path(payload["source"], internal=True).exists()
                    else fs.manifest(
                        payload["source"],
                        internal=payload["internal_source"],
                        controls=bool(payload.get("task_change")),
                    )
                )
                != payload["manifest"]
            ):
                raise MapCoreConflict(
                    "Filesystem outcome changed; inspect/recover before releasing its lease"
                )
            with self.store.transaction(self.project_id) as tx:
                self.tasks._live(tx.conn)
                current = self._record(tx.conn, operation_id)
                if current["revision"] != row["revision"]:
                    raise MapCoreConflict("File change advanced concurrently")
                return self._save(
                    tx, current, {**payload, "status": "cancelled"}, "file.change_cancelled", actor
                )

    def execute(self, operation_id):
        """Trusted runner/recovery entry; never directly dispatched by a model."""
        identity(operation_id, "file operation ID")
        with self.store.read_snapshot() as conn:
            operation = self._record(conn, operation_id)['payload']['operation']
            content_write = operation == 'write'
        if operation == 'publish':
            from .task_unit_publication import execute_publication
            return execute_publication(self, operation_id)
        if operation in {'discard_version', 'discard_plan', 'discard_results'}:
            from .task_version_discard import execute
            return execute(self, operation_id)
        if operation in {'discard_run', 'delete_run'}:
            from .task_run_discard import execute
            return execute(self, operation_id)
        if content_write:
            from .mapcore_content import execute_write
            return execute_write(self, operation_id)
        fs = self._filesystem()
        with fs.runner_lock(operation_id):
            with self.store.read_snapshot() as conn:
                row = self._record(conn, operation_id)
                payload = deepcopy(row["payload"])
            if payload["status"] == "completed":
                return self._receipt(row)
            if payload["status"] not in LOCKED:
                raise ValueError("File change is not approved")
            try:
                source, destination = payload["source"], payload["destination"]
                src, dst = fs.path(source, internal=True), fs.path(destination, internal=True)
                if src.exists():
                    if dst.exists():
                        raise MapCoreConflict(
                            "Both source and destination exist; nothing will be overwritten"
                        )
                    if (
                        fs.manifest(
                            source,
                            internal=payload["internal_source"],
                            controls=bool(payload.get("task_change")),
                        )
                        != payload["manifest"]
                    ):
                        raise MapCoreConflict("Source changed after preview; nothing was moved")
                    fs.move_no_replace(source, destination)
                elif not dst.exists() and not payload.get("source_missing"):
                    raise MapCoreConflict("Neither approved source nor destination exists")
                from .mapcore_content import stat_token
                verified_tokens = {
                    destination + ('/' + item['name'] if item['name'] != '.' else ''):
                    stat_token(fs.path(destination + ('/' + item['name'] if item['name'] != '.' else ''), internal=True))
                    for item in payload['manifest']
                }
                if (
                    []
                    if payload.get("source_missing") and not dst.exists()
                    else fs.manifest(
                        destination,
                        internal=payload["internal_destination"],
                        controls=bool(payload.get("task_change")),
                    )
                ) != payload["manifest"]:
                    raise MapCoreConflict(
                        "Destination differs from the approved content; inspect recovery"
                    )
                return self._commit(row, payload, verified_tokens)
            except (OSError, ValueError, MapCoreConflict) as exc:
                with self.store.transaction(self.project_id) as tx:
                    current = self._record(tx.conn, operation_id)
                    if current["payload"]["status"] in LOCKED:
                        self._save(
                            tx,
                            current,
                            {
                                **current["payload"],
                                "status": "recovery_required",
                                "error": str(exc)[:500],
                            },
                            "file.recovery_required",
                            FILE_ACTOR,
                        )
                raise

    def _commit(self, row, payload, verified_tokens=None):
        fs = self._filesystem()
        from .mapcore_content import stat_token
        verified_tokens = verified_tokens or {}
        with self.store.transaction(self.project_id) as tx:
            self.tasks._live(tx.conn)
            if any(stat_token(fs.path(path, internal=True)) != token for path, token in verified_tokens.items()):
                raise MapCoreConflict('Destination changed during verification; inspect recovery')
            current = self._record(tx.conn, payload["operation_id"])
            if current["revision"] != row["revision"]:
                raise MapCoreConflict("File change advanced concurrently")
            if payload["artifact_revisions"] != self._artifacts(tx.conn, payload["source"]):
                raise MapCoreConflict(
                    "Artifact identities changed; verified files require reconciliation"
                )
            if payload.get("task_change"):
                from .mapcore_task_files import apply_task_change

                apply_task_change(self, tx, payload)
            moved = {}
            for aid in payload["affected_artifact_ids"]:
                old = self.store._entity(tx.conn, self.project_id, "artifact", aid)
                data = deepcopy(old["payload"])
                location = payload["destination"] + data["path"][len(payload["source"]) :]
                aliases = list(dict.fromkeys([*data.get("path_aliases", []), data["path"]]))
                aliases = [p for p in aliases if p.startswith("outputs/") and p != location]
                data.update(
                    path=location,
                    path_aliases=aliases,
                    availability=(
                        "trashed"
                        if payload["operation"] == "trash"
                        else payload["artifact_availability"][aid]
                    ),
                    file_operation_id=payload["operation_id"],
                )
                event = "artifact.deleted" if payload["operation"] == "trash" else "artifact.moved"
                if data["availability"] == "available":
                    data.pop("verification_issue", None)
                tx.put(
                    "artifact",
                    aid,
                    data,
                    expected_revision=old["revision"],
                    actor=FILE_ACTOR,
                    event_type=event,
                    operation_id=payload["operation_id"],
                    idempotency_key=payload["operation_id"] + ":artifact:" + fingerprint(aid)[:32],
                    owner_id=old["owner_id"],
                    related_task_ids=payload["related_task_ids"],
                )
                moved[aid] = data
            # Current graph references follow stable artifact IDs. Historical plans,
            # contracts, execution results and acceptance evidence remain immutable.
            for edge in self._rows(tx.conn, "dependency"):
                data = deepcopy(edge["payload"])
                artifact = moved.get(data.get("artifact_id"))
                if artifact:
                    data["input_ref"] = {
                        **data.get("input_ref", {}),
                        "path": artifact["path"],
                        "availability": artifact["availability"],
                    }
                    tx.put(
                        "dependency",
                        edge["entity_id"],
                        data,
                        expected_revision=edge["revision"],
                        actor=FILE_ACTOR,
                        event_type="dependency.updated",
                        operation_id=payload["operation_id"],
                        idempotency_key=payload["operation_id"]
                        + ":edge:"
                        + fingerprint(edge["entity_id"])[:32],
                        owner_id=edge["owner_id"],
                        related_task_ids=[data["producer_id"], data["consumer_id"]],
                    )
            if payload.get("undo_of"):
                previous = self._record(tx.conn, payload["undo_of"])
                if previous["payload"].get("reversed_by"):
                    raise MapCoreConflict("The source operation has already been restored")
                self._save(
                    tx,
                    previous,
                    {**previous["payload"], "reversed_by": payload["operation_id"]},
                    "file.change_restored",
                    FILE_ACTOR,
                )
            payload.update(status="completed", completed_at=now(), error="")
            from .mapcore_content import sync_managed_index
            sync_managed_index(self, tx, payload, fs, verified_tokens)
            return self._save(tx, row, payload, "file.change_applied", FILE_ACTOR)

    def preview_publication_recovery(self, action_id, run_id):
        from .task_publication_recovery import preview
        return preview(self, action_id, run_id)

    def recover_publication(self, action_id, run_id, *, actor, approval_hash):
        from .task_publication_recovery import recover
        return recover(self, action_id, run_id, actor=actor, approval_hash=approval_hash)

    def verify_run_completion(self, action_id, run_id, *, paths):
        """Verify live-run deliverables without publishing or accepting a goal."""
        from .task_completion_service import verify_completion
        return verify_completion(self, action_id, run_id, paths)

    def verify_staged_completion(self, action_id, run_id, *, paths):
        """Server-only revalidation after process exit/bounded acceptance repair."""
        from .task_completion_service import verify_completion
        return verify_completion(self, action_id, run_id, paths, exited=True)

    def repair_staged_outputs(self, action_id, run_id, *, files, expected):
        from .task_acceptance_repair import repair_outputs
        return repair_outputs(self, action_id, run_id, files, expected=expected)

    def publish_outputs(self, action_id, run_id, *, paths, request_id):
        """Verify actual files before they can support Observer result review.

        No inference of scientific success, and no human goal acceptance here.
        Only files reported by this exited native run inside its frozen root may
        acquire that producer identity. A model cannot pass arbitrary metadata.
        """
        if not isinstance(paths, list) or not paths or len(paths) > 1000:
            raise ValueError("Provide 1-1000 reported output files")
        fs = self._filesystem()
        verified = {}
        verified_tokens = {}
        with self.store.read_snapshot() as conn:
            verification_seq = self.tasks._live(conn)["head_seq"]
            run = self.store._entity(
                conn, self.project_id, "execution_run", action_id + ":" + run_id
            )
            contract = self.store._entity(
                conn, self.project_id, "execution_contract", action_id + ":" + run_id
            )
            if (
                not run
                or not contract
                or run["payload"].get("runtime_active")
                or run["payload"]["status"]
                not in {"reviewing", "completed", "needs_attention", "failed", "interrupted"}
            ):
                raise ValueError("Output publication requires a verified, exited native execution")
            root = contract["payload"]["output_dir"]
            allowed = set(run["payload"].get("reported_outputs", []))
            acceptance = run["payload"].get("acceptance_check") or {}
            if contract["payload"].get("acceptance_required") and acceptance.get("status") not in {"passed", "repaired"}:
                raise MapCoreConflict("Acceptance must pass before outputs can be published")
            from backend.services.runtime.source_first_gate import require_saved_source_check
            require_saved_source_check(contract["payload"], acceptance)
            approved = {v["path"]: v for v in acceptance.get("verified_outputs", [])}
        for path in dict.fromkeys(paths):
            path = relative_path(path)
            if not path or path not in allowed or not path.startswith(root.rstrip("/") + "/"):
                raise ValueError(
                    "Output was not reported inside this execution's frozen output folder"
                )
            rows = fs.manifest(path, internal=bool(contract["payload"].get("publication")))
            if contract["payload"].get("acceptance_required") and (
                    path not in approved or len(rows) != 1 or any(
                        rows[0].get(k) != approved[path].get(k) for k in ("sha256", "bytes"))):
                raise MapCoreConflict("Output changed after original-request acceptance: " + path)
            if len(rows) != 1 or rows[0]["directory"]:
                raise ValueError("Publish individual regular output files, not unverified folders")
            verified[path] = rows[0]
            from .mapcore_content import stat_token
            token = stat_token(fs.path(path, internal=bool(contract["payload"].get("publication"))))
            if not token or token[:4] != [rows[0]['device'], rows[0]['inode'], rows[0]['bytes'], rows[0]['mtime_ns']]:
                raise MapCoreConflict('Output changed during verification')
            verified_tokens[path] = token

        def apply(tx, operation):
            assert_files_idle(tx.conn, self.project_id, list(verified))
            assert_runtime_idle(self.store, tx.conn, self.project_id, list(verified))
            assert_verification_epoch(tx.conn, self.project_id, list(verified), verification_seq)
            artifact_ids = []
            for path, stamp in verified.items():
                from .mapcore_content import index_entry, stat_token
                if stat_token(fs.path(path, internal=bool(contract["payload"].get("publication")))) != verified_tokens[path]:
                    raise MapCoreConflict('Output changed before publication')
                aid = "art_" + fingerprint([self.project_id, action_id, run_id, path])[:40]
                old = self.store._entity(tx.conn, self.project_id, "artifact", aid)
                data = {
                    "path": path,
                    "availability": "available",
                    "producer_action_id": action_id,
                    "producer_execution_run_id": run_id,
                    "producer_plan_version": contract["payload"].get("plan_version"),
                    "producer_plan_ref": deepcopy(contract["payload"].get("plan_ref")),
                    "sha256": stamp["sha256"],
                    "bytes": stamp["bytes"],
                    "verified_stamp": stamp,
                    **({"staged": True} if contract["payload"].get("publication") else {}),
                }
                if old:
                    if old["deleted"] or any(old["payload"].get(k) != v for k, v in data.items()
                        if k not in {"producer_plan_version", "producer_plan_ref"} or k in old["payload"]):
                        raise MapCoreConflict(
                            "Published output changed; do not silently replace evidence"
                        )
                else:
                    tx.put(
                        "artifact",
                        aid,
                        data,
                        expected_revision=0,
                        actor=FILE_ACTOR,
                        event_type="artifact.registered",
                        operation_id=operation,
                        idempotency_key=operation + ":" + aid,
                        owner_id=run["owner_id"],
                        related_task_ids=[action_id],
                    )
                artifact_ids.append(aid)
                index_entry(self, tx, path, verified_tokens[path], operation_id=operation)
                parent = fs.path(path, internal=bool(contract["payload"].get("publication"))).parent
                while parent != fs.root:
                    index_entry(self, tx, parent.relative_to(fs.root).as_posix(), stat_token(parent), operation_id=operation)
                    parent = parent.parent
            return {
                "ok": True,
                "action_id": action_id,
                "execution_run_id": run_id,
                "artifact_ids": artifact_ids,
                "scientific_result_reviewed": False,
            }

        return self.tasks._command(
            "files.publish",
            request_id,
            FILE_ACTOR,
            {"action_id": action_id, "run_id": run_id, "verified": verified},
            apply,
            _allow_system=True,
        )

    def revalidate_artifacts(self, artifact_ids, *, restore_unavailable=False):
        """Explicit File Service inspection; cursors themselves never scan disk.

        An external edit/delete makes evidence unavailable, not scientifically
        failed or deleted. Never guess that a same-named file elsewhere is it.
        Recovery may restore unavailability only when the registered original
        digest matches again. Staged paths use the protected Runtime verifier,
        not the ordinary file watcher, and never imply scientific acceptance.
        """
        if not isinstance(artifact_ids, list) or not artifact_ids or len(artifact_ids) > 1000:
            raise ValueError("Inspect 1-1000 artifact identities at a time")
        fs, inspected = self._filesystem(), []
        with self.store.read_snapshot() as conn:
            verification_seq = self.tasks._live(conn)["head_seq"]
            for aid in dict.fromkeys(artifact_ids):
                row = self.store._entity(conn, self.project_id, "artifact", aid)
                allowed = {"available", "unavailable"} if restore_unavailable else {"available"}
                if not row or row["deleted"] or row["payload"].get("availability") not in allowed:
                    raise ValueError("Only current, available artifacts may be revalidated")
                assert_files_idle(conn, self.project_id, [row["payload"]["path"]])
                inspected.append(row)
        results = []
        for row in inspected:
            payload = row["payload"]
            try:
                entries = fs.manifest(payload["path"], internal=bool(payload.get("staged")))
                valid = (
                    len(entries) == 1
                    and not entries[0]["directory"]
                    and (
                        payload.get("sha256") == entries[0]["sha256"]
                        and payload.get("bytes") == entries[0]["bytes"]
                    )
                )
                reason = "Content differs from the verified output" if not valid else ""
            except (OSError, ValueError):
                valid, reason = False, "Recorded file is missing or unsafe to verify"
            results.append((row, valid, reason))
        with self.store.transaction(self.project_id) as tx:
            self.tasks._live(tx.conn)
            receipts = []
            assert_verification_epoch(
                tx.conn,
                self.project_id,
                [row["payload"]["path"] for row in inspected],
                verification_seq,
            )
            for row, valid, reason in results:
                current = self.store._entity(tx.conn, self.project_id, "artifact", row["entity_id"])
                if not current or current["revision"] != row["revision"]:
                    raise MapCoreConflict(
                        "Artifact changed during verification; retry its current identity"
                    )
                assert_files_idle(tx.conn, self.project_id, [row["payload"]["path"]])
                if not valid:
                    if row["payload"].get("availability") == "unavailable" and row["payload"].get("verification_issue") == reason:
                        receipts.append({"artifact_id": row["entity_id"], "available": False, "reason": reason})
                        continue
                    tx.put(
                        "artifact",
                        row["entity_id"],
                        {
                            **row["payload"],
                            "availability": "unavailable",
                            "verification_issue": reason,
                        },
                        expected_revision=row["revision"],
                        actor=FILE_ACTOR,
                        event_type="artifact.unavailable",
                        idempotency_key="verify:"
                        + fingerprint([row["entity_id"], row["revision"]]),
                        owner_id=row["owner_id"],
                        related_task_ids=[row["payload"]["producer_action_id"]],
                    )
                elif row["payload"].get("availability") == "unavailable":
                    # Restore only the original verified bytes, never adopt an
                    # edited file or infer scientific completion from its name.
                    tx.put(
                        "artifact", row["entity_id"],
                        {**row["payload"], "availability": "available", "verification_issue": ""},
                        expected_revision=row["revision"], actor=FILE_ACTOR,
                        event_type="artifact.revalidated",
                        idempotency_key="reverify:" + fingerprint([row["entity_id"], row["revision"]]),
                        owner_id=row["owner_id"],
                        related_task_ids=[row["payload"]["producer_action_id"]],
                    )
                receipts.append(
                    {"artifact_id": row["entity_id"], "available": valid, "reason": reason}
                )
            return receipts
