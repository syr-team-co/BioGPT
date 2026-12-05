"""Runtime's MapCore persistence adapter, not another execution engine.

No method launches a container or model request. A native dispatcher must use
the frozen contract and idempotent launch_key, then forward real callbacks here.
The legacy Docker/Agent dispatcher remains fenced until its file operations and
process-reconciliation transport have been migrated.
"""

from dataclasses import dataclass, field

from backend.services.mapcore.binding import resolve
from backend.services.mapcore.query import public_data
from backend.services.mapcore.store import canonical


@dataclass(frozen=True)
class RuntimeClaim:
    action_id: str
    execution_run_id: str
    owner: str
    token: str = field(repr=False)


class MapCoreExecutionBridge:
    def __init__(self, project_path, claim: RuntimeClaim):
        self.binding = resolve(project_path)
        if not self.binding or not isinstance(claim, RuntimeClaim):
            raise ValueError("A live MapCore binding and private Runtime claim are required")
        self.claim = claim
        self.executions = self.binding.executions()

    def _args(self):
        return dict(owner=self.claim.owner, token=self.claim.token)

    def reserve(self, *, capacity, request_id):
        return self.executions.claim(
            self.claim.action_id,
            self.claim.execution_run_id,
            **self._args(),
            capacity=capacity,
            request_id=request_id,
        )

    def frozen_contract(self):
        return self.executions.contract(
            self.claim.action_id, self.claim.execution_run_id, **self._args()
        )

    def on_started(self, dispatch_id, *, event_id):
        return self.executions.started(
            self.claim.action_id,
            self.claim.execution_run_id,
            **self._args(),
            dispatch_id=dispatch_id,
            request_id=event_id,
        )

    def on_tool_call(self, phase, call, *, event_id):
        return self.executions.record_call(
            self.claim.action_id,
            self.claim.execution_run_id,
            **self._args(),
            phase=phase,
            call=call,
            request_id=event_id,
        )

    def on_checkpoint(self, checkpoint, *, event_id):
        return self.executions.checkpoint(
            self.claim.action_id,
            self.claim.execution_run_id,
            **self._args(),
            payload=checkpoint,
            request_id=event_id,
        )

    def on_paused(self, pause_token, *, event_id):
        return self.executions.acknowledge_pause(
            self.claim.action_id,
            self.claim.execution_run_id,
            **self._args(),
            pause_token=pause_token,
            request_id=event_id,
        )

    def on_exit(self, outcome, summary="", reported_outputs=(), *, event_id):
        return self.executions.finish(
            self.claim.action_id,
            self.claim.execution_run_id,
            **self._args(),
            outcome=outcome,
            summary=summary,
            reported_outputs=list(reported_outputs),
            request_id=event_id,
        )

    def continuation_context(self):
        contract = self.frozen_contract()
        ref = contract.get("checkpoint_ref")
        if not ref:
            return None
        checkpoint = self.binding.store.get_entity(
            self.binding.project_id,
            "execution_checkpoint",
            ref["entity_id"],
            revision=ref["revision"],
        )
        if (
            not checkpoint
            or checkpoint["payload"].get("action_id") != self.claim.action_id
            or checkpoint["payload"].get("execution_run_id") != contract["base_execution_run_id"]
        ):
            raise ValueError(
                "Continuation checkpoint does not match the confirmed source execution"
            )
        context = public_data(checkpoint["payload"])
        text = canonical(context.get("context", {}))
        if len(text) > 8000:
            context["context"] = {
                "next_step": str(context["context"].get("next_step", ""))[:2000],
                "excerpt": text[:6000],
                "truncated": True,
                "detail_ref": ref,
            }
        count = int(context.get("tool_call_count") or 0)
        trace = self.executions.trace(
            self.claim.action_id,
            contract["base_execution_run_id"],
            offset=max(0, count - 8),
            limit=8,
        )
        # This is a continuation outline, not the full transcript in every model
        # request. Complete calls remain available through the paged trace API.
        trace["calls"] = [
            {
                "call_id": c["call_id"],
                "sequence": c["sequence"],
                "tool": c["tool"],
                "status": c["status"],
                "exit_code": c.get("exit_code"),
                "decision_summary": c.get("decision_summary", "")[:400],
                "result_excerpt": c.get("result", "")[:800],
            }
            for c in trace["calls"]
        ]
        result = {
            "checkpoint_ref": ref,
            "checkpoint": context,
            "previous_trace": trace,
            "instruction": "Continue from the saved next step and actual tool receipts. Do not blindly repeat completed calls.",
        }
        from backend.services.mapcore.assumption_resolution import POLICY_FIELD, POLICY_VERSION
        if contract.get(POLICY_FIELD) == POLICY_VERSION:
            records = self.executions.assumption_resolution_records(self.claim.action_id, self.claim.execution_run_id)
            if records:
                result["assumption_resolutions"] = records
                result["assumption_resolution_note"] = (
                    "Prior evidence-backed model interpretations, still subject to acceptance, not new user requirements. "
                    "Recheck only if inputs/definitions changed; preserve explicit user constraints. "
                    "A new correction may cite a previous decision_id for its sealed evidence quotes."
                )
        return result


def callback_bridge(project_path, action_id, run_id, claim, *, session_id):
    """Only called after the existing service selected MapCore authority."""
    if (
        not isinstance(claim, RuntimeClaim)
        or not run_id
        or claim.action_id != action_id
        or claim.execution_run_id != run_id
    ):
        raise ValueError("MapCore callbacks require an exact run-bound private Runtime claim")
    bridge = MapCoreExecutionBridge(project_path, claim)
    if bridge.executions.tasks.current(action_id)[0]["session_id"] != session_id:
        raise ValueError("Runtime callback belongs to a different Execution Session")
    return bridge
