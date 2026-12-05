"""Resolve declared input paths against SQL provenance, never chat text or disk.

The original dependency baseline stays visible. Current-plan links may change;
obsolete extra links become historical revisions, not fabricated live inputs.
"""

from copy import deepcopy
from pathlib import PurePosixPath

from sqlalchemy import select

from . import schema as db
from .artifact_semantics import is_plan_output_placeholder as _plan_output_placeholder
from .store import fingerprint


def relative_path(value, project_root="", *, allow_root_name=False):
    from backend.services.session.plan_input_paths import normalize_input_paths
    try:
        candidate = value
        # Future outputs may be root-level directories or extensionless files.
        # Input declarations still need explicit ./ names to distinguish paths
        # from prose. This opt-in changes syntax only, not scope or existence.
        if allow_root_name and isinstance(value, str):
            candidate = value.strip().strip("`").replace("\\", "/")
            if "/" not in candidate:
                candidate = "./" + candidate
        normalize_input_paths([candidate])
    except ValueError:
        return None  # Historical descriptive inputs must never become inferred edges.
    text = str(value).strip().strip("`").replace("\\", "/")
    prefixes = ["/workspace/project_data/"]
    if project_root:
        prefixes.append(project_root.replace("\\", "/").rstrip("/") + "/")
    for prefix in prefixes:
        if text.startswith(prefix):
            text = text[len(prefix) :]
            break
    if (
        not text
        or text == "."
        or text.startswith("/")
        or ":" in text
        or ".." in PurePosixPath(text).parts
    ):
        return None
    return str(PurePosixPath(text))


def _available_directory(artifact):
    return (
        artifact.get("availability") == "available"
        and (artifact.get("verified_stamp") or {}).get("directory") is True
        and not artifact.get("archived")
        and not artifact.get("staged")
    )


def resolve_inputs(tx, action_id, inputs, *, expand_directories=False):
    entities = (
        tx.conn.execute(
            select(db.entities).where(
                db.entities.c.project_id == tx.project_id,
                (
                    db.entities.c.deleted.is_(False)
                    | db.entities.c.entity_type.in_(["artifact", "task"])
                ),
                db.entities.c.entity_type.in_(["artifact", "task", "task_bundle"]),
            )
        )
        .mappings()
        .all()
    )
    tasks = {r["entity_id"]: r["payload"] for r in entities if r["entity_type"] == "task"}
    deleted_tasks = {
        r["entity_id"] for r in entities if r["entity_type"] == "task" and r["deleted"]
    }
    roots = {
        r["entity_id"]: r["payload"].get("root_dir")
        for r in entities
        if r["entity_type"] == "task_bundle"
    }
    roots.update(
        {key: value.get("task_root_dir") or roots.get(key) for key, value in tasks.items()}
    )
    artifacts = {
        r["entity_id"]: {
            **r["payload"],
            "artifact_id": r["entity_id"],
            **({"availability": "deleted"} if r["deleted"] else {}),
        }
        for r in entities
        if r["entity_type"] == "artifact"
    }
    project_root = tx.store._project(tx.conn, tx.project_id)["source_path"]
    by_path = {}
    for artifact in artifacts.values():
        # Old plan text may name a moved file. Its stable artifact identity,
        # not the containing task folder, determines the current location.
        for value in dict.fromkeys([artifact.get("path", ""), *artifact.get("path_aliases", [])]):
            path = relative_path(value, project_root)
            if path:
                by_path.setdefault(path, []).append(artifact)

    def canonical_producer(source):
        producer, seen = source.get("producer_action_id"), set()
        while producer in tasks and tasks[producer].get("merged_into_action_id") and producer not in seen:
            seen.add(producer)
            producer = tasks[producer]["merged_into_action_id"]
        return producer if producer in tasks and producer not in deleted_tasks and producer not in seen else None

    def source_ref(source, raw):
        producer = source.get("producer_action_id")
        canonical = canonical_producer(source)
        return {
            "declared_input": raw,
            "path": source.get("path"),
            "artifact_id": source.get("artifact_id"),
            "producer_action_id": producer,
            **({"canonical_producer_action_id": canonical} if canonical != producer else {}),
            "producer_execution_run_id": source.get("producer_execution_run_id") or "",
            "availability": source.get("availability", "recorded"),
        }

    # Only current, published files prove a folder has usable contents. Index
    # canonical paths (not aliases), with real path-component boundaries.
    directories = {}
    for artifact in artifacts.values():
        path = relative_path(artifact.get("path", ""), project_root)
        if (not path or artifact.get("availability") != "available"
                or artifact.get("archived") or artifact.get("staged")
                or (artifact.get("verified_stamp") or {}).get("directory")
                or not canonical_producer(artifact)):
            continue
        for parent in PurePosixPath(path).parents:
            if str(parent) != ".":
                directories.setdefault(str(parent), []).append(artifact)

    refs, unresolved = [], []
    for raw in inputs:
        artifact_id = raw.removeprefix("artifact://") if raw.startswith("artifact://") else ""
        path = relative_path(raw, project_root) if not artifact_id else None
        candidates = (
            ([artifacts[artifact_id]] if artifact_id in artifacts else [])
            if artifact_id
            else by_path.get(path, [])
        )
        children = directories.get(path, []) if not artifact_id else []
        if children and all(_plan_output_placeholder(a) or _available_directory(a) for a in candidates):
            # An obsolete/current *directory promise* must not mask files that
            # were actually published under it. Never apply this exception to
            # an exact file tombstone or an explicit artifact:// identity.
            paths = [a["path"] for a in children]
            if len(paths) != len(set(paths)):
                unresolved.append({"input": raw, "reason": "Folder contains ambiguous artifact identities at the same path; query HiRes before execution"})
                continue
            if expand_directories:
                refs.extend({**source_ref(a, raw), "input_directory": path}
                            for a in sorted(children, key=lambda a: (a["path"], a["artifact_id"])))
            else:
                # Keep the planning graph compact; execution pins each file.
                for producer in sorted({canonical_producer(a) for a in children}):
                    refs.append({"declared_input": raw, "path": path,
                                 "producer_action_id": producer, "availability": "not_verified"})
            continue
        matched = bool(candidates)
        candidates = [
            a
            for a in candidates
            if a.get("availability") not in {"superseded", "trashed", "deleted", "unavailable", "withdrawn"}
            and not a.get("archived") and not a.get("staged")
        ]
        if matched and not candidates:
            unresolved.append(
                {
                    "input": raw,
                    "reason": "Registered artifact is unavailable; do not infer availability from its folder",
                }
            )
            continue
        # A fulfilled output wins over an old promise, but different actual
        # run identities at the same path remain ambiguous.
        actual = [a for a in candidates if a.get("availability") != "planned"]
        if actual:
            candidates = actual
        distinct = {
            (
                a.get("producer_action_id"),
                a.get("producer_execution_run_id") or "",
                a.get("artifact_id"),
            )
            for a in candidates
        }
        if len(distinct) == 1:
            source = candidates[0]
            if not canonical_producer(source):
                unresolved.append({"input": raw, "reason": "Producer is not in the live map"})
                continue
            refs.append(source_ref(source, raw))
            continue
        if len(distinct) > 1 or artifact_id:
            unresolved.append(
                {
                    "input": raw,
                    "reason": "Artifact identity is missing or ambiguous; query HiRes before execution",
                }
            )
            continue
        owners = [
            (len(root), owner)
            for owner, root in roots.items()
            if root
            and owner in tasks
            and owner not in deleted_tasks
            and path
            and (path == root or path.startswith(root.rstrip("/") + "/"))
        ]
        if owners:
            longest = max(length for length, _ in owners)
            owners = {owner for length, owner in owners if length == longest}
            if len(owners) == 1:
                refs.append(
                    {
                        "path": path,
                        "producer_action_id": owners.pop(),
                        "availability": "not_verified",
                    }
                )
                continue
        unresolved.append(
            {"input": raw, "reason": "No unique registered producer; may be raw input"}
        )
    return refs, unresolved


def sync_links(tx, task, refs, *, initial, actor, operation_id):
    action_id = task["action_id"]
    frozen = task.get("dependency_baseline_frozen")
    if frozen is None:
        # Read-only compatibility for pending tasks created before the explicit
        # marker existed. Never freeze an unexecuted draft just because it is old.
        frozen = bool(task.get("execution_run_id") or task.get("prior_execution_run_id") or task.get("last_completed"))
        if not frozen:
            frozen = tx.conn.execute(select(db.entities.c.entity_id).where(
                db.entities.c.project_id == tx.project_id, db.entities.c.entity_type == "execution_run",
                db.entities.c.payload["action_id"].as_string() == action_id).limit(1)).first() is not None
    desired = {}
    for ref in refs:
        producer = ref.get("canonical_producer_action_id") or ref.get("producer_action_id")
        if not producer or producer == action_id:
            continue
        payload = {
            "producer_id": producer,
            "consumer_id": action_id,
            "artifact_id": ref.get("artifact_id", ""),
            "producer_run_id": ref.get("producer_execution_run_id", ""),
            "baseline": initial,
            "plan_revision": task["plan_version"],
            "input_ref": deepcopy(ref),
        }
        desired["edge_" + fingerprint(payload)[:32]] = payload
    existing = (
        tx.conn.execute(
            select(db.entities).where(
                db.entities.c.project_id == tx.project_id,
                db.entities.c.entity_type == "dependency",
                db.entities.c.deleted.is_(False),
            )
        )
        .mappings()
        .all()
    )
    for old in existing:
        payload = old["payload"]
        if (
            payload.get("consumer_id") != action_id
            or (payload.get("baseline") and frozen and not initial)
            or old["entity_id"] in desired
        ):
            continue
        tx.put(
            "dependency",
            old["entity_id"],
            payload,
            expected_revision=old["revision"],
            actor=actor,
            event_type="dependency.updated",
            idempotency_key=operation_id + ":remove:" + fingerprint(old["entity_id"])[:24],
            operation_id=operation_id,
            owner_id=old["owner_id"],
            deleted=True,
            related_task_ids=[action_id],
        )
    for edge_id, payload in desired.items():
        old = tx.store._entity(tx.conn, tx.project_id, "dependency", edge_id)
        tx.put(
            "dependency",
            edge_id,
            payload,
            expected_revision=(old or {}).get("revision", 0),
            actor=actor,
            event_type="dependency.updated",
            idempotency_key=operation_id + ":edge:" + edge_id,
            operation_id=operation_id,
            owner_id=task["specialist_instance_id"],
            related_task_ids=[payload["producer_id"], action_id],
        )
