"""Read-only delivery/update projection over trusted task receipts, not file mtimes."""
from __future__ import annotations

from backend.services.files import task_bundle_service as bundles


def project_updates(project_path: str) -> dict:
    from backend.services.specialist.task_planning_service import action_snapshot, hint_details as planning_hint
    registered = [s for s in bundles.states(project_path) if s and not s.get("deleted")]
    runs = {}
    for state in registered:
        for summary in state.get("runs") or []:
            run = dict(summary)
            # Old receipts predate the compact input-provenance index. Read them
            # without rewriting Session, the graph, or exported task files.
            if "input_refs" not in run:
                try:
                    receipt = bundles.read_json(bundles._store(project_path) / bundles._key(state["action_id"])
                                                / "runs" / f"{bundles._key(run['execution_run_id'])}.json")
                    run["input_refs"] = receipt.get("input_refs") or []
                    run["output_files"] = receipt.get("output_files") or receipt.get("outputs") or []
                    run["planned_skills"] = receipt.get("planned_skills") or []
                except (ValueError, OSError):
                    run["input_refs"] = []
            runs[(state["action_id"], run["execution_run_id"])] = run

    def available(state, run):
        if not run or run.get("status") != "completed" or not run.get("output_dir"):
            return False
        try:
            return bundles.safe_path(project_path, run["output_dir"]).is_dir()
        except (ValueError, OSError):
            return False

    latest = {}
    for state in registered:
        completed = [runs[(state["action_id"], r["execution_run_id"])] for r in state.get("runs") or []
                     if available(state, r)]
        if completed:
            latest[state["action_id"]] = completed[-1]

    artifact_runs = {}
    for (producer, run_id), run in runs.items():
        for ref in (run.get("actual_output_refs") or []) + (run.get("planned_output_refs") or []):
            if ref.get("artifact_id"):
                artifact_runs.setdefault((producer, ref["artifact_id"]), set()).add(run_id)

    def sources(action_id, run, visited=None):
        visited = set() if visited is None else visited
        key = (action_id, run.get("execution_run_id"))
        if key in visited:
            return set()
        visited.add(key)
        result = set()
        for ref in run.get("input_refs") or []:
            producer, source_run = ref.get("producer_action_id"), ref.get("producer_execution_run_id")
            if producer and not source_run:
                # Legacy references have artifact identity but no run identity.
                # Resolve only a unique trusted producer receipt, never latest.
                matches = artifact_runs.get((producer, ref.get("artifact_id")), set())
                if len(matches) == 1:
                    source_run = next(iter(matches))
            if not producer or not source_run:
                continue
            source = (producer, source_run)
            if producer == action_id:
                if source in runs:
                    result.update(sources(action_id, runs[source], visited))
            else:
                result.add(source)
        return result

    indexed_sources = {identity: sources(identity, run) for identity, run in latest.items()}
    consumers = {}
    for identity, references in indexed_sources.items():
        for reference in references:
            consumers.setdefault(reference, set()).add(identity)
    by_id = {state["action_id"]: state for state in registered}
    result = {}
    session_cache = {}  # Request-local: shared Specialist Sessions are read once.
    for state in registered:
        identity = state["action_id"]
        delivered = latest.get(identity)
        candidates = []
        if delivered:
            consumed = indexed_sources[identity]
            producers = {key[0] for key in consumed}
            cutoff = delivered.get("completed_at") or ""
            outputs = [ref.get("path", "") for ref in delivered.get("actual_output_refs") or []]
            outputs += [ref.get("path", "") if isinstance(ref, dict) else str(ref) for ref in delivered.get("output_files") or []]
            writing = any(str(path or '').lower().endswith(".docx") for path in outputs) or any(
                (skill.get("skill_id") if isinstance(skill, dict) else skill) == "write-scientific-manuscript"
                for skill in delivered.get("planned_skills") or [])
            related = set(producers)
            if writing:
                for reference in consumed:
                    related.update(consumers.get(reference, set()))
            for producer in sorted(related):
                other = by_id.get(producer)
                candidate = latest.get(producer)
                if not other or producer == identity or not candidate or (producer, candidate["execution_run_id"]) in consumed:
                    continue
                # No keyword/LLM inference or arbitrary new-file alerts. A newer
                # upstream version, or a later result with a shared task source,
                # is a candidate for human review, never mandatory invalidation.
                if producer in producers:
                    reason = "A referenced upstream task has a newly completed version"
                elif (cutoff and (candidate.get("completed_at") or "") > cutoff
                      and consumed.intersection(indexed_sources[producer])):
                    reason = "A newly completed task references the same source as the original"
                else:
                    continue
                candidates.append({"action_id": producer, "task_no": other.get("task_no"),
                                   "execution_run_id": candidate["execution_run_id"],
                                   "title": candidate.get("title"), "output_dir": candidate["output_dir"],
                                   "reason": reason})
        try:
            action = action_snapshot(project_path, state, session_cache=session_cache)
        except (OSError, ValueError, KeyError):
            action = None
        result[identity] = {
            **planning_hint(project_path, state, session_cache=session_cache),
            "current_execution_run_id": (action.get("execution_run_id") if action else
                                         state.get("current_execution_run_id") or state.get("latest_execution_run_id")),
            "completed_run": ({key: delivered.get(key) for key in (
                "execution_run_id", "attempt_no", "status", "output_dir", "summary", "completed_at")}
                if delivered else None),
            "candidates": candidates[:8], "candidate_count": len(candidates),
        }
    return result
