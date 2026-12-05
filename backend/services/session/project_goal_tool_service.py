"""Project-bound goal tool adapter, ready for native/JSON Chat tool registration.

Identity arguments must come from Gateway/Binding. No acceptance operation is
offered to a Specialist, and this adapter never falls back to legacy files.
"""

from backend.services.mapcore.binding import resolve
from backend.services.mapcore.events import Actor


def project_goals(
    project_path,
    *,
    specialist_instance_id,
    chat_session_id,
    request_id,
    operation,
    expected_map_version=None,
    direction="",
    milestones=None,
    aim_id="",
    artifact_ids=None,
    conclusion="",
):
    bound = resolve(project_path)
    if not bound:
        raise ValueError("Project goal tool requires a live MapCore binding")
    if not specialist_instance_id or not chat_session_id:
        raise ValueError("Gateway-bound Specialist and Chat Session identities are required")
    actor = Actor("specialist", specialist_instance_id, chat_session_id)
    goals = bound.goals()
    if operation == "get":
        outline = bound.store.lowres(bound.project_id, specialist_id=specialist_instance_id)
        return {
            "authority": "mapcore",
            "specialist_instance_id": specialist_instance_id,
            "map_version": outline["specialist_goal_version"],
            "direction": outline["specialist_goal"],
            "milestones": [
                {
                    "milestone_id": row["id"],
                    **{k: row[k] for k in ("title", "status", "focused", "acceptance")},
                }
                for row in outline["aims"]
            ],
            "aim_total": outline["aim_total"],
            "aim_status_counts": outline["aim_status_counts"],
            "detail_hint": "This is a bounded outline. Query HiRes specialist_goal or aim detail by identity for full direction, omitted aims and evidence; do not treat missing rows as deletions.",
        }
    if operation == "update":
        return goals.update(
            specialist_id=specialist_instance_id,
            direction=direction,
            milestones=milestones,
            actor=actor,
            expected_version=expected_map_version,
            request_id=request_id,
        )
    if operation == "request_completion":
        return goals.request_completion(
            specialist_id=specialist_instance_id,
            aim_id=aim_id,
            artifact_ids=artifact_ids,
            conclusion=conclusion,
            actor=actor,
            expected_version=expected_map_version,
            request_id=request_id,
        )
    raise ValueError(
        "Goal tool supports get, additive update or request_completion; never human acceptance"
    )
