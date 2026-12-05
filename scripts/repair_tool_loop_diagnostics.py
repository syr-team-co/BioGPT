"""Repair a failed model-request run's misleading zero-call summary (dry-run by default)."""
from __future__ import annotations

import argparse
import json
import shutil
import uuid
from pathlib import Path

from backend.services.files import task_bundle_service as bundles
from backend.services.biolab.worker import worker_execution_session_service as sessions


def repair(project: str, action_id: str, run_id: str, *, apply: bool = False) -> dict:
    with bundles.transaction(project), sessions._SESSION_ACTION_LOCK:
        state = bundles.read_task(project, action_id, refresh=False)
        if not state or state.get("deleted") or state.get("merged_into_action_id"):
            raise ValueError("Task unavailable")
        session = sessions.get_execution_session(project, state["session_id"])
        action = sessions.get_execution_action(project, state["session_id"], action_id)
        if not action or action.get("execution_run_id") != run_id or action.get("status") != "failed":
            raise ValueError("Only the exact current failed run may be corrected")
        trace, error = action.get("tool_calls") or [], str(action.get("error") or "")
        if not trace or "Codex OAuth request failed" not in error or "0 call(s) recorded" not in str(action.get("summary") or ""):
            return {"changed": False, "reason": "No matching diagnostic defect"}
        old_summary = action["summary"]
        summary = (f"Tool Call loop failed. {len(trace)} call(s) recorded and "
                   f"{len(action.get('output_files') or [])} file(s) found (including platform report/manifest). "
                   f"Reason: {error[:1500]}")
        result = {"action_id": action_id, "execution_run_id": run_id, "status": "failed",
                  "tool_calls": len(trace), "summary": summary, "changed": apply}
        if not apply:
            return result
        root = Path(project).resolve()
        backup = root / ".biolab" / "diagnostic_repairs" / bundles._key(action_id) / uuid.uuid4().hex
        backup.mkdir(parents=True)
        session_path = Path(sessions.execution_session_file_path(project, state["session_id"]))
        store = bundles._store(project) / bundles._key(action_id)
        output_root = bundles.safe_path(project, action["output_dir"])
        for label, source in (("session.json", session_path), ("receipt.json", store / "runs" / f"{bundles._key(run_id)}.json"),
                              ("report.md", output_root / "report.md"), ("state.json", store / "state.json")):
            if source.is_file():
                shutil.copy2(source, backup / label)
        answer = (f"任务未完成：模型请求失败。已保留 {len(trace)} 次工具调用记录。原因：{error}。"
                  "可选择“断点续作”，先核查已有进度；当前不代表分析完成。")
        digest = dict(action.get("result_digest") or {})
        digest.update(direct_answer=answer, key_observations=[],
                      limitations=[item for item in digest.get("limitations", [])
                                   if item != "No Tool Call result was recorded for this confirmed action."],
                      next_step="Resume from this run and inspect saved Tool Call results before continuing.")
        action.update(summary=summary, result_digest=digest)
        session = sessions._put_execution_action(session, action, select=False)
        sessions._write_json_atomic(str(session_path), session)
        bundles.sync_execution(project, session, action)
        from backend.services.biolab.task_output_layout_service import finalize_task_report
        finalize_task_report(project, action=action, status="failed", summary=answer)
        bundles._event(project, action_id, "diagnostics_corrected", {
            "execution_run_id": run_id, "previous_summary": old_summary, "summary": summary,
            "backup_dir": backup.relative_to(root).as_posix(), "status_unchanged": True,
        })
        from backend.routes.worker_routes import _project_execution_action_to_plan
        _project_execution_action_to_plan(project, session, action_id)
        result["backup_dir"] = backup.relative_to(root).as_posix()
        return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", required=True)
    parser.add_argument("--action-id", required=True)
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    print(json.dumps(repair(args.project, args.action_id, args.run_id, apply=args.apply), ensure_ascii=False))
