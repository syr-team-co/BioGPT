"""Read-only input existence checks for NEW Task Plans, not execution approval.

Only stat the declared inputs. Do not scan directories, hash large datasets, or
require this new task's future outputs to exist. Run-time checks remain separate.
"""

import stat

from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.planning_dependencies import relative_path

from .mapcore_filesystem import ProjectFilesystem


def _future_inputs(tx):
    artifacts, tasks = db.entities.alias("planned"), db.entities.alias("producer")
    rows = tx.conn.execute(
        select(artifacts.c.entity_id, artifacts.c.payload, tasks.c.payload.label("producer"))
        .join(
            tasks,
            (tasks.c.project_id == artifacts.c.project_id)
            & (tasks.c.entity_type == "task")
            & (tasks.c.entity_id == artifacts.c.payload["producer_action_id"].as_string()),
        )
        .where(
            artifacts.c.project_id == tx.project_id,
            artifacts.c.entity_type == "artifact",
            artifacts.c.deleted.is_(False),
            tasks.c.deleted.is_(False),
            artifacts.c.payload["availability"].as_string() == "planned",
        )
    ).mappings()
    paths, ids = set(), {}
    for row in rows:
        artifact, producer = row["payload"], row["producer"]
        if (
            producer.get("status")
            in {"completed", "failed", "needs_attention", "cancelled", "rejected"}
            or producer.get("merged_into_action_id")
            or artifact.get("archived")
            or artifact.get("staged")
            or artifact.get("producer_plan_version") != producer.get("plan_version")
        ):
            continue
        path = artifact.get("path")
        if not path:
            continue
        paths.add(path)
        ids[row["entity_id"]] = path
        # A registered task result folder can be used before its promised
        # contents exist. Arbitrary descendants of that folder cannot.
        for root in (producer.get("task_root_dir"), producer.get("output_dir")):
            if root and path.startswith(root.rstrip("/") + "/"):
                paths.add(root.rstrip("/"))
    return paths, ids


def validate_new_task_inputs(tx, inputs):
    if not inputs:
        return
    root = tx.store._project(tx.conn, tx.project_id)["source_path"]
    fs = ProjectFilesystem(root)
    future_paths, future_ids = _future_inputs(tx)
    invalid = []
    for raw in inputs:
        value = raw
        if raw.startswith("artifact://"):
            artifact_id = raw.removeprefix("artifact://")
            row = tx.store._entity(tx.conn, tx.project_id, "artifact", artifact_id)
            data = (row or {}).get("payload", {})
            if (
                not row
                or row["deleted"]
                or data.get("availability")
                in {"superseded", "trashed", "deleted", "unavailable", "withdrawn"}
            ):
                invalid.append((raw, "Registered input is missing or unavailable."))
                continue
            value = future_ids.get(artifact_id) or data.get("path", "")
        project_roots = {".", "./", "/workspace/project_data", str(fs.root)}
        path = "." if value.rstrip("/") in project_roots else relative_path(value, str(fs.root))
        try:
            if path is None:
                raise ValueError("Use an exact path inside the current project.")
            target = fs.root if path == "." else fs.path(path, internal=True)
            try:
                mode = target.stat().st_mode
            except FileNotFoundError:
                if path in future_paths:
                    continue
                raise ValueError(
                    "Path does not exist and is not a registered upstream expected output."
                ) from None
            if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
                raise ValueError("Input must be an ordinary file or directory.")
        except (OSError, ValueError) as exc:
            invalid.append((raw, str(exc)))
    if invalid:
        details = "\n".join(f"- {path}: {reason}" for path, reason in invalid)
        raise ValueError(
            "Task plan was not saved. Invalid input paths:\n"
            + details
            + "\nUse query_project_map to read HiRes task/artifact details or project_files to list "
            "the actual directories. Correct these inputs and resubmit the same plan in this turn. "
            "Do not guess folder names or claim the plan was saved. No task number was allocated."
        )
