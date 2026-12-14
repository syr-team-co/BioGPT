"""Pure SQL projections for the existing cards/canvas; reads never repair state."""

from collections import defaultdict
from copy import deepcopy

from sqlalchemy import select

from . import schema as db
from .events import Actor
from .query import public_data
from .store import MapCoreConflict, fingerprint
from .read_models import CardSnapshot, run_index, call_activity_index


def presentation(plan):
    # Presentation can change without authorizing task edits or accepting results.
    return {
        "team_roster": deepcopy(plan.get("team_roster") or []),
        "project_name": plan.get("project_name", ""),
        "positions": {
            str(n.get("action_id") or n.get("id")): deepcopy(n.get("position"))
            for n in plan.get("nodes", [])
            if isinstance(n, dict) and n.get("position")
        },
        "layout": deepcopy(plan.get("layout") or {}),
    }


def save_presentation(bound, plan, *, expected_revision=None, trusted_team=False):
    with bound.store.transaction(bound.project_id) as tx:
        bound.tasks()._live(tx.conn)
        old = bound.store._entity(tx.conn, bound.project_id, "workspace_view", "canvas")
        revision = (old or {}).get("revision", 0)
        if expected_revision is not None and int(expected_revision) != revision:
            raise MapCoreConflict("Workspace layout changed; refresh before saving")
        data = presentation(plan)
        if old:
            data["project_metadata"] = old["payload"].get("project_metadata", {})
        # Ordinary canvas saves cannot replace membership or project identity.
        # Those are changed by the dedicated, validated Team service.
        if old and not trusted_team:
            data["team_roster"] = old["payload"].get("team_roster", [])
            data["project_name"] = old["payload"].get("project_name", "")
        if old and old["payload"] == data:
            return revision
        receipt = tx.put(
            "workspace_view",
            "canvas",
            data,
            expected_revision=revision,
            actor=Actor("human", "workspace-ui"),
            event_type="workspace.view_updated",
            operation_id="layout:" + fingerprint([revision, data]),
            idempotency_key="layout:" + fingerprint([revision, data]),
        )
        return receipt["after_revision"]


def save_team(bound, plan):
    """Only validated Specialist Team commands may change this roster index."""
    roster = plan.get("team_roster") or []
    keys = [r.get("roster_entry_id") for r in roster]
    if any(not key for key in keys) or len(keys) != len(set(keys)):
        raise ValueError("Team roster requires distinct stable identities")
    if plan.get("layout_revision") is None:
        raise MapCoreConflict("Reload Team before changing membership")
    return save_presentation(
        bound, plan, expected_revision=plan["layout_revision"], trusted_team=True
    )


def session_list(bound):
    with bound.store.read_snapshot() as conn:
        bound.tasks()._live(conn)
        ids = list(
            conn.execute(
                select(db.entities.c.entity_id)
                .where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type == "execution_session",
                    db.entities.c.deleted.is_(False),
                )
                .order_by(db.entities.c.updated_at.desc())
            ).scalars()
        )
    return [bound.tasks().session_view(sid) for sid in ids]


def task_summary(action):
    digest = action.get("result_digest") or {}
    return digest.get("direct_answer") or digest.get("conclusion") or action.get("summary", "")


def project_flow(bound):
    tasks = bound.tasks()
    with bound.store.read_snapshot() as conn:
        project = tasks._live(conn)
        records = list(
            conn.execute(
                select(db.entities).where(
                    db.entities.c.project_id == bound.project_id,
                    db.entities.c.entity_type.in_(["task", "execution_session", "workspace_view"]),
                )
            ).mappings()
        )
        layout_row = next(
            (
                r
                for r in records
                if r["entity_type"] == "workspace_view" and r["entity_id"] == "canvas"
            ),
            None,
        )
        layout = (layout_row or {}).get("payload", {})
        task_rows = {r["entity_id"]: r for r in records if r["entity_type"] == "task"}
        sessions = {r["entity_id"]: r["payload"] for r in records if r["entity_type"] == "execution_session"}
        runs = run_index(conn, bound.project_id, summary_only=True)
        activity = call_activity_index(conn, bound.project_id,
            [r["payload"].get("execution_run_id") for r in task_rows.values() if not r["deleted"]])

        roots = {}

        def canonical(aid):
            seen = set()
            root = None
            while aid in task_rows and aid not in seen:
                if aid in roots:
                    root = roots[aid]
                    break
                seen.add(aid)
                row = task_rows[aid]
                if row["payload"].get("merged_into_action_id"):
                    aid = row["payload"]["merged_into_action_id"]
                else:
                    root = None if row["deleted"] else aid
                    break
            for member in seen:
                roots[member] = root
            return root

        edges, baseline_edges = set(), set()
        for edge in conn.execute(
            select(db.dependencies).where(db.dependencies.c.project_id == bound.project_id)
        ).mappings():
            source, target = canonical(edge["producer_id"]), canonical(edge["consumer_id"])
            if source and target and source != target:
                edges.add((source, target))
                if edge["baseline"]:
                    baseline_edges.add((source, target))
        history = defaultdict(list)
        for run in runs:
            if root := canonical(run.get("action_id")):
                history[root].append(run)
        outputs = defaultdict(list)
        result_paths = {}
        e = db.entities.c
        for artifact in conn.execute(select(
            e.entity_id, e.payload["path"].as_string().label("path"),
            e.payload["producer_action_id"].as_string().label("producer"),
            e.payload["archived"].label("archived"), e.payload["staged"].label("staged"),
        ).where(
            e.project_id == bound.project_id, e.entity_type == "artifact", e.deleted.is_(False),
            e.payload["availability"].as_string() == "available",
        )).mappings():
            if root := canonical(artifact["producer"]):
                outputs[root].append(artifact["path"])
            if not artifact["archived"] and not artifact["staged"]:
                result_paths[artifact["entity_id"]] = artifact["path"]

        cards = CardSnapshot.load(conn, bound.project_id, task_rows, result_paths)
        ordered_edges = sorted(edges)
        inputs, baseline_inputs = defaultdict(list), defaultdict(list)
        for source, target in ordered_edges:
            inputs[target].append(source)
            if (source, target) in baseline_edges:
                baseline_inputs[target].append(source)
        nodes = []
        statuses = {
            "awaiting_confirmation": "proposed",
            "completed": "success",
            "failed": "error",
            "needs_attention": "blocked",
            "interrupted": "blocked",
            "reviewing": "running",
            "confirmed": "queued",
            "queued_resources": "queued",
            "stopping": "running",
        }
        for aid, row in sorted(task_rows.items(), key=lambda x: x[1]["display_id"]):
            if row["deleted"]:
                continue
            state, action = tasks._view(conn, row, cards=cards)
            for field in ("tool_calls", "run_history", "runtime_events", "events", "logs"):
                action.pop(field, None)
            session = sessions.get(state["session_id"], {})
            owner = {**(session.get("metadata") or {}), **action}
            node = {
                **action,
                "id": aid,
                "action_id": aid,
                "type": "execution_action",
                "action_status": action["status"],
                "action_version": action["version"],
                "status": statuses.get(action["status"], action["status"]),
                "action_updated_at": action.get("updated_at"),
                "activity": activity.get(action.get("execution_run_id")),
                "execution_session_id": state["session_id"],
                "inputs": action.get("inputs", []),
                "outputs": outputs[aid],
                "dependencies": inputs[aid],
                "input_refs": [{"producer_action_id": s} for s in inputs[aid]],
                "graph_baseline": {"dependencies": baseline_inputs[aid]},
                "selected_worker_id": owner.get("worker_id"),
                "selected_worker_name": owner.get("worker_name"),
                "selected_roster_entry_id": owner.get("roster_entry_id"),
                "worker_type": owner.get("worker_type"),
                "specialist_instance_id": row["owner_id"],
                "label": action.get("title"),
                "step_name": action.get("title"),
                "summary": task_summary(action),
                "run_history": history[aid],
            }
            if aid in layout.get("positions", {}):
                node["position"] = deepcopy(layout["positions"][aid])
            nodes.append(node)
        return public_data(
            {
                "authority": "mapcore",
                "schema": "mapcore.canvas.v1",
                "project_id": bound.project_id,
                "project_name": layout.get("project_name") or project["name"],
                "nodes": nodes,
                "edges": [{"source": s, "target": t} for s, t in ordered_edges],
                "team_roster": layout.get("team_roster", []),
                "layout": layout.get("layout", {}),
                "map_revision": project["head_seq"],
                "layout_revision": (layout_row or {}).get("revision", 0),
                "updated_at": project["updated_at"],
            }
        )
