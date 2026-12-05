"""A Task Agent must finish work explicitly, not merely finish a chat reply.

The verifier is supplied by the trusted Runtime/File Service. Nothing here
publishes files, changes a frozen Plan, or performs another model review.
"""
from copy import deepcopy


FINISH_TASK_SPEC = {
    "description": (
        "Finish this Task Run after reading/checking its actual results. Submit a concise "
        "result summary and deliverable file/folder paths under the current Run directory. "
        "File Service expands folders into nonempty regular files, deduplicates them and "
        "verifies the actual files; rejected completion returns to this same loop. "
        "Use status=blocked and a concrete reason if work cannot continue. A directory "
        "listing or a promise of future work is not task completion."
    ),
    "parameters": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "status": {"type": "string", "enum": ["completed", "blocked"]},
            "summary": {"type": "string", "minLength": 1, "maxLength": 16000},
            "outputs": {"type": "array", "maxItems": 1000,
                        "items": {"type": "string", "minLength": 1},
                        "description": "Deliverable files or folders, relative to this Run directory (tables, tables/result.csv), project-relative, or absolute under the current Run. Folders expand recursively; individual files also satisfy their expected parent folder. Include scripts, figures, tables and reports, never empty folders, control files or prior-run inputs."},
            "limitations": {"type": "array", "maxItems": 20,
                            "items": {"type": "string", "maxLength": 2000}},
            "reason": {"type": "string", "maxLength": 4000,
                       "description": "Required for blocked: the actual obstacle, not a request to confirm the already-confirmed Plan again."},
            "explanation": {"type": "string"},
        },
        "required": ["status", "summary", "outputs"],
    },
}


class TaskCompletionControl:
    MAX_REJECTIONS = 3

    def __init__(self, verifier, resolution_recorder=None, *, source_verifier=None, delivery_path=None):
        self.verifier = verifier
        self.resolution_recorder = resolution_recorder
        self.source_verifier = source_verifier
        # Server-bound target, never a model-supplied path. Only activated on
        # an exclusively serialization-related rejection from the source gate.
        self.delivery_path = delivery_path
        self.format_only_stamps = None
        self.receipt = None
        self.rejections = 0
        self.last_issue = ""

    @property
    def exhausted(self):
        return self.rejections >= self.MAX_REJECTIONS and self.receipt is None

    def reject(self, issue):
        self.rejections += 1
        self.last_issue = str(issue)[:4000]
        return (
            "Task completion was not accepted: " + self.last_issue
            + " Continue the SAME Run with the tool results already in this conversation. "
            "Do not restart the Plan, replay completed operations, or ask for Start again. "
            "Read/check the actual outputs, then call finish_task; if genuinely blocked, "
            "call finish_task(status=blocked) with the specific reason."
        )

    def finish(self, args, *, verified_summary=None):
        verified = None
        try:
            if self.receipt is not None:
                raise ValueError("This Run already has a completion receipt")
            status = args.get("status")
            summary = args.get("summary")
            outputs = args.get("outputs")
            limitations = args.get("limitations", [])
            resolutions = args.get("assumption_resolutions")
            if "source_submission" in args and (not callable(self.source_verifier) or status != "completed"):
                raise ValueError("Evidence of a correction belongs only to a completed source-first Run")
            if "assumption_resolutions" in args and not isinstance(resolutions, list):
                raise ValueError("assumption_resolutions must be an array")
            if resolutions is not None and (not callable(self.resolution_recorder) or status != "completed"):
                raise ValueError("Assumption resolutions require a new-policy completed Run; blocked work cannot approve an interpretation")
            if status not in {"completed", "blocked"}:
                raise ValueError("Use completed or blocked")
            if verified_summary is not None and (not callable(verified_summary) or status != "completed"
                    or not callable(self.source_verifier)):
                raise ValueError("Conditional finish requires a trusted source-first verifier")
            if verified_summary is None and (not isinstance(summary, str) or not summary.strip() or len(summary) > 16000):
                raise ValueError("Provide a concise actual result summary")
            if not isinstance(outputs, list) or len(outputs) > 1000 or any(
                    not isinstance(p, str) or not p.strip() for p in outputs):
                raise ValueError("Provide output file or folder paths")
            if not isinstance(limitations, list) or len(limitations) > 20 or any(
                    not isinstance(v, str) or len(v) > 2000 for v in limitations):
                raise ValueError("Provide a short limitations list")
            if status == "blocked":
                reason = args.get("reason")
                if not isinstance(reason, str) or not reason.strip() or len(reason) > 4000:
                    raise ValueError("A blocked Run needs its concrete reason")
                verified = {}
            else:
                # This callback checks the server-owned Run/contract and real
                # bytes, plus any frozen opt-in analysis-evidence policy. A
                # verifier rejection occurs before a completion receipt exists
                # and returns through the existing same-Run retry budget.
                # Model-supplied names cannot fabricate producer identity.
                verified = self.verifier(outputs)
                if not isinstance(verified, dict) or not verified.get("verified"):
                    raise ValueError("File Service did not return a verified completion receipt")
                if self.source_verifier is not None:
                    if self.format_only_stamps is not None and self._other_stamps(verified) != self.format_only_stamps:
                        raise ValueError("Format repair may not drop, alter or add other deliverables")
                    source = self.source_verifier(verified, args.get("source_submission"))
                    # A now-visible genuine contradiction can require analysis;
                    # do not trap a substantive issue in the format-only lane.
                    self.format_only_stamps = None
                    if not isinstance(source, dict) or source.get("status") not in {"verified", "unverified"}:
                        raise ValueError((source or {}).get("reason") or "Conflicting source and deliverable")
                    verified = {**verified, "source_first_receipt": source}
                    if args.get("source_submission") is not None:
                        verified["source_submission"] = deepcopy(args["source_submission"])
            # Only after real files pass. Failure returns to the same loop;
            # an audit receipt is not permission to publish or alter the Plan.
            if verified_summary is not None:
                summary = verified_summary(verified)
                if not isinstance(summary, str) or not summary.strip() or len(summary) > 16000:
                    raise ValueError("Verified files did not produce a bounded result summary")
            resolution_receipt = self.resolution_recorder(resolutions, verified) if resolutions else None
            self.receipt = {
                **deepcopy(verified), "status": status, "summary": summary.strip(),
                "limitations": limitations,
                **({"assumption_resolution_receipt": resolution_receipt} if resolution_receipt else {}),
                **({"reason": reason.strip()} if status == "blocked" else {}),
            }
            return 0, {"accepted": True, "status": status,
                       "outputs": self.receipt.get("output_paths", [])}
        except (OSError, ValueError, RuntimeError) as exc:
            from backend.services.runtime.analysis_evidence_errors import AnalysisEvidenceError
            from backend.services.runtime.source_conditional_finish import NotAutomaticallyVerifiable
            if isinstance(exc, NotAutomaticallyVerifiable):
                return 1, {"accepted": False, "reason": str(exc), "retry_scope": "same_run"}
            if isinstance(exc, AnalysisEvidenceError):
                if (self.source_verifier is not None and self.delivery_path and verified and exc.issues and
                        all(i.get("code") == "delivery_shape" and i.get("repair_class") == "metadata_only" for i in exc.issues)):
                    self.format_only_stamps = self._other_stamps(verified)
                return 1, {"accepted": False, "reason": self.reject(exc),
                    "issues": deepcopy(exc.issues), "retry_scope": "same_run",
                    **({"allowed_repair": "Use write_file/edit_file on /workspace/project_data/" + self.delivery_path
                        + " only. Other artifacts are pinned. Submit the same outputs via finish_task."}
                       if self.format_only_stamps is not None else {}),
                    "repair_hint": (
                        "For metadata_only issues, edit only the evidence metadata using the existing "
                        "verified outputs; do not rerun completed analyses. For verification_required "
                        "issues, inspect the cited existing evidence before deciding whether any analysis "
                        "change is needed. Resolve blocked_by dependencies first, then call finish_task "
                        "once with all independent issues addressed. Do not restart or replan."
                    )}
            return 1, {"accepted": False, "reason": self.reject(exc)}

    def _other_stamps(self, verified):
        return {r["path"]: (r["sha256"], r["bytes"]) for r in verified["verified_outputs"]
                if r["path"] != self.delivery_path}

    def result_summary(self):
        if not self.receipt:
            return "Task incomplete: completion could not be verified. " + self.last_issue
        text = self.receipt["summary"]
        if self.receipt["status"] == "blocked":
            text += "\nBlocked: " + self.receipt["reason"]
        if self.receipt["limitations"]:
            text += "\nLimitations: " + "; ".join(self.receipt["limitations"])
        return text
