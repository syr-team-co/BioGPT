"""Research Workspace landing page backed exclusively by HiRes."""

from .events import Actor
from .store import MapCoreConflict, fingerprint
from .views import project_flow, task_summary


def workspace_bundle(bound):
    """Compatibility-shaped read model for /workspace/load, without repair writes."""
    from sqlalchemy import select
    from . import schema as db
    from .query import public_data
    from backend.services.shared.chat_history_archive_service import read_history_events, read_history_messages
    from backend.services.biolab.workspace.workspace_bundle_service import read_memory_summary

    goal = bound.goals().view()
    with bound.store.read_snapshot() as conn:
        artifacts = list(conn.execute(select(db.entities.c.payload).where(
            db.entities.c.project_id == bound.project_id,
            db.entities.c.entity_type == 'artifact', db.entities.c.deleted.is_(False),
        ).order_by(db.entities.c.updated_at.desc()).limit(200)).scalars())
    return {
        'authority': 'mapcore', 'folder': bound.project_path, 'plan': project_flow(bound),
        'chat_events': read_history_events(bound.project_path),
        'chat_messages': read_history_messages(bound.project_path),
        'profile': goal['direction'], 'memory_summary': read_memory_summary(bound.project_path),
        'artifacts': public_data(artifacts), 'goals': goal,
    }


def _landing_view(bound):
    """The picker needs card text, not file lists, dependencies, traces or Run history."""
    from sqlalchemy import select
    from . import schema as db
    from .query import public_data
    from .read_models import CardSnapshot

    tasks = bound.tasks()
    with bound.store.read_snapshot() as conn:
        project = tasks._live(conn)
        canvas = bound.store._entity(conn, bound.project_id, "workspace_view", "canvas")
        layout = (canvas or {}).get("payload", {})
        rows = conn.execute(select(db.entities).where(
            db.entities.c.project_id == bound.project_id,
            db.entities.c.entity_type == "task",
            db.entities.c.deleted.is_(False),
        )).mappings()
        by_id = {row["entity_id"]: row for row in rows}
        cards = CardSnapshot.load(conn, bound.project_id, by_id, result_paths={})
        nodes = []
        for row in sorted(by_id.values(), key=lambda item: item["display_id"]):
            _, action = tasks._view(conn, row, cards=cards)
            fields = ["action_id", "version", "title", "specialist_instance_id", "worker_name", "error"]
            if action["status"] == "awaiting_confirmation":
                fields.extend(("instruction", "expected_outputs"))
            nodes.append({
                **{k: action[k] for k in fields if k in action},
                "objective": action.get("objective"),
                "action_status": action["status"],
                "summary": task_summary(action),
            })
        return public_data({
            "nodes": nodes,
            "project_name": layout.get("project_name") or project["name"],
            "map_revision": project["head_seq"],
            "team_roster": layout.get("team_roster", []),
        }), canvas


def workspace(bound, *, overview=False):
    if overview:
        flow, row = _landing_view(bound)
    else:
        flow = project_flow(bound)
        row = bound.store.get_entity(bound.project_id, "workspace_view", "canvas")
    goal = bound.goals().view()
    metadata = (row or {}).get("payload", {}).get("project_metadata", {})
    tasks = [
        {**n, "task_id": n["action_id"], "status": n["action_status"], "task_version": n["version"]}
        for n in flow["nodes"]
    ]
    outcomes = [
        t
        for t in tasks
        if t["status"] in {"completed", "failed", "cancelled", "interrupted", "needs_attention"}
    ]
    active = [
        t
        for t in tasks
        if t["status"]
        in {"confirmed", "queued", "queued_resources", "running", "paused", "stopping", "reviewing"}
    ]
    return {
        "schema": "mapcore.workspace.v1",
        "authority": "mapcore",
        "project": {
            **metadata,
            "project_id": bound.project_id,
            "project_path": bound.project_path,
            "name": flow["project_name"],
            "metadata_version": (row or {}).get("revision", 0),
            "objective": goal["direction"],
            "goal_version": goal["map_version"],
            "constraints": metadata.get("constraints", []),
            "observer_revision": flow["map_revision"],
        },
        "needs_your_decision": [t for t in tasks if t["status"] == "awaiting_confirmation"],
        "in_progress": active,
        "recent_outcomes": outcomes[-20:][::-1],
        "artifacts": [],
        "decisions": [],
        "timeline": [],
        "resources": {"counts": {"specialists": len(flow["team_roster"]), "runtimes": len(active)}},
    }


def update_project(bound, data):
    # Metadata and overall goal share the same project lock/transaction. Reuse
    # the goal-domain validator without accepting model-written completion.
    actor = Actor("human", "local-workspace-user")
    with bound.store.transaction(bound.project_id) as tx:
        row = bound.store._entity(tx.conn, bound.project_id, "workspace_view", "canvas")
        revision = (row or {}).get("revision", 0)
        if data.get("expected_metadata_version") != revision:
            raise MapCoreConflict("Project changed; reload before saving")
        value = dict((row or {}).get("payload", {}))
        fields = ("description", "tags", "domain_pack", "service_scenario", "constraints")
        metadata = {
            **value.get("project_metadata", {}),
            **{k: data[k] for k in fields if k in data},
        }
        value.update(
            project_metadata=metadata,
            project_name=str(data.get("name") or value.get("project_name") or "Project"),
        )
        operation = "project-edit:" + fingerprint([revision, data])
        if "objective" in data:
            goals = bound.goals()
            current = goals._version(tx.conn, "", int(data.get("expected_goal_version") or 0))
            direction = str(data["objective"]).strip()
            if len(direction) > 6000:
                raise ValueError("Project goal is too long")
            goals._touch(tx, current, "", direction, actor=actor, operation=operation)
        tx.put(
            "workspace_view",
            "canvas",
            value,
            expected_revision=revision,
            actor=actor,
            event_type="workspace.view_updated",
            operation_id=operation,
            idempotency_key=operation,
        )
    return workspace(bound)["project"]
