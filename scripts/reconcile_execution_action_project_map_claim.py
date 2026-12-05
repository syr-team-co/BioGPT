from __future__ import annotations

import argparse
import json
from typing import Any

from backend.routes.worker_routes import _submit_execution_action_project_map_claim
from backend.services.biolab.worker.worker_execution_session_service import (
    get_execution_session,
)


def _find_action(session: dict[str, Any], action_id: str) -> dict[str, Any]:
    for action in list(session.get("actions") or []):
        if isinstance(action, dict) and str(action.get("action_id") or "") == action_id:
            return action
    current = session.get("current_action")
    if isinstance(current, dict) and str(current.get("action_id") or "") == action_id:
        return current
    raise ValueError(f"Execution Action not found in Session: {action_id}")


def main() -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Retry one evidence-backed Execution Action completion claim against "
            "the latest stable Project Map milestone."
        )
    )
    parser.add_argument("--project", required=True)
    parser.add_argument("--session-id", required=True)
    parser.add_argument("--action-id", required=True)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Apply the reconciliation. Without this flag, print the stored claim only.",
    )
    args = parser.parse_args()

    session = get_execution_session(args.project, args.session_id)
    action = _find_action(session, args.action_id)
    if not args.apply:
        print(
            json.dumps(
                {
                    "action_id": args.action_id,
                    "status": action.get("status"),
                    "target_milestone_ids": action.get("target_milestone_ids") or [],
                    "target_project_map_version": action.get(
                        "target_project_map_version"
                    ),
                    "project_map_completion_claim": action.get(
                        "project_map_completion_claim"
                    ),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0

    claim_session = dict(session)
    claim_session["current_action"] = action
    reconciled = _submit_execution_action_project_map_claim(
        project_path=args.project,
        execution_session=claim_session,
        result_digest=dict(action.get("result_digest") or {}),
        output_files=list(action.get("output_files") or []),
    )
    updated = _find_action(reconciled, args.action_id)
    print(
        json.dumps(
            {
                "action_id": args.action_id,
                "project_map_completion_claim": updated.get(
                    "project_map_completion_claim"
                ),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
