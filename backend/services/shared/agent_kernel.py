"""Shared, non-authoritative model-turn and tool-receipt kernel.

Hosts retain their tool registries, persistence, permissions, termination rules
and native conversation scopes. This module cannot run a tool, publish a file,
change a Run or choose a provider. A retained process/cursor is not shared here.
"""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
import hashlib
import json
import os
from typing import Any, Callable

from .tool_call_protocol import ToolProtocolError, validate_call

SHARED_ENGINE_VERSION = "shared-v1"
LEGACY_ENGINE_VERSION = "legacy"


def engine_enabled(kind: str, version: str | None = None) -> bool:
    """Pinned Runs never follow a global flag. Only new Chat turns may opt in.

    Admission/contract versions are server-owned, not model/tool arguments.
    The flag does not disable a pinned in-flight v2 Run during rollout rollback.
    """
    if kind not in {"chat", "run"}:
        raise ValueError("Unknown agent scope kind")
    if version not in (None, "", LEGACY_ENGINE_VERSION, SHARED_ENGINE_VERSION):
        raise ValueError("Unsupported execution engine version; do not silently replay with another engine")
    if version:
        return version == SHARED_ENGINE_VERSION
    if kind == "run":
        return False
    return os.getenv("BIOGPT_AGENT_KERNEL_V2", "0").strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class KernelScope:
    kind: str
    project: str
    specialist_id: str
    scope_id: str

    def __post_init__(self):
        if self.kind not in {"chat", "run"}:
            raise ValueError("Unknown agent scope kind")
        for value in (self.project, self.specialist_id, self.scope_id):
            if not isinstance(value, str) or not value.strip() or len(value) > 4096 or "\x00" in value:
                raise ValueError("A bounded, server-bound agent scope is required")

    @property
    def key(self) -> str:
        return _digest([self.kind, self.project, self.specialist_id, self.scope_id])


@dataclass(frozen=True)
class AgentPolicy:
    kind: str
    termination: str


CHAT_POLICY = AgentPolicy("chat", "host_receipt_or_answer")
RUN_POLICY = AgentPolicy("run", "host_finish_task_verification")


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":"), allow_nan=False).encode()).hexdigest()


class CallIdentityConflict(ToolProtocolError):
    pass


class UnknownCallEffects(ToolProtocolError):
    pass


class CallLedger:
    """One scope's in-memory duplicate guard, never the durable authority.

    Only an identical call ID can reuse its own known result. Equal command text
    with a new ID is a new call, not a cache hit. Hosts must persist started before
    effects and completed before mark_completed; uncertainty is not permission
    to retry. Restart/Resume reconciliation remains the host's responsibility.
    """
    def __init__(self, scope: KernelScope):
        self.scope = scope
        self._calls: dict[str, dict[str, Any]] = {}

    def begin(self, call_id: str, name: str, args: dict) -> tuple[bool, Any]:
        if not isinstance(call_id, str) or not call_id or len(call_id) > 512 or "\x00" in call_id:
            raise ToolProtocolError("A bounded tool call ID is required")
        signature = _digest([self.scope.key, name, args])
        prior = self._calls.get(call_id)
        if prior is not None:
            if prior["signature"] != signature:
                raise CallIdentityConflict("Call ID already used with different arguments; no operation was executed")
            if prior["status"] != "completed":
                raise UnknownCallEffects("Prior call effects are not reconciled; inspect its durable receipt before retrying")
            return True, deepcopy(prior["result"])
        self._calls[call_id] = {"signature": signature, "status": "started"}
        return False, None

    def mark_completed(self, call_id: str, result: Any, *, effects_unknown: bool = False) -> None:
        row = self._calls.get(call_id)
        if row is None or row["status"] != "started":
            raise ToolProtocolError("Only a started call can receive a completion receipt")
        row["status"] = "unknown" if effects_unknown else "completed"
        if not effects_unknown:
            row["result"] = deepcopy(result)

    def pending(self, call_id: str) -> bool:
        return self._calls.get(call_id, {}).get("status") == "started"


class ModelTurnDriver:
    """Shared request/control/schema boundary, with provider and host callbacks.

    Provider wire formats, image inputs and opaque response metadata pass through
    untouched. No fallback, extra model request or tool replay is introduced.
    check_control is the host's existing pause/cancel gate and raises its own
    domain exception, so Chat cancellation and Run pause keep their semantics.
    """
    def __init__(self, scope: KernelScope, policy: AgentPolicy, *, check_control: Callable[[], None]):
        if policy.kind != scope.kind:
            raise ValueError("Policy and agent scope must match")
        self.scope, self.policy = scope, policy
        self.check_control = check_control
        self.calls = CallLedger(scope)
        self.request_count = 0

    def request(self, adapter: Callable[[], Any]):
        self.check_control()
        self.request_count += 1
        result = adapter()
        self.check_control()
        if not isinstance(result, tuple) or len(result) != 2:
            raise ToolProtocolError("Provider adapter must return content and tool calls")
        # In particular do not turn SDK tool-call objects into another wire
        # shape or reformat JSON text committed by a native resume adapter.
        return result

    def validate_call(self, name, arguments, specs):
        self.check_control()
        return validate_call(name, arguments, specs)
