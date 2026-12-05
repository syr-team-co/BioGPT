from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import replace
from typing import Any, Callable

from backend.services.biolab.worker import worker_registry_service
from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json
from backend.services.gateway.domain import BindingDecision, MessageEnvelope, utc_now_iso
from backend.services.gateway.project_binding_store import (
    BindingNotFoundError,
    ProjectBindingStore,
)
from backend.services.specialist.legacy_binding_bridge_service import (
    ensure_legacy_worker_project_instance,
)
from backend.services.specialist.specialist_system_service import specialist_system

logger = logging.getLogger(__name__)


class BindingResolutionError(RuntimeError):
    """Raised when an envelope cannot be routed without guessing."""


def _positive_int(value: Any) -> int:
    try:
        parsed = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _clean(value: Any) -> str:
    return str(value or "").strip()


class BindingEngine:
    """Resolve messages to Specialist instances using deterministic precedence."""

    def __init__(
        self,
        *,
        store: ProjectBindingStore | None = None,
        specialist_service=None,
        worker_registry=worker_registry_service,
        plan_loader: Callable[[str], dict[str, Any] | None] = load_plan_json,
        legacy_bridge: Callable[..., Any] = ensure_legacy_worker_project_instance,
    ) -> None:
        self.store = store or ProjectBindingStore()
        self.specialists = specialist_service or specialist_system
        self.worker_registry = worker_registry
        self.plan_loader = plan_loader
        self.legacy_bridge = legacy_bridge

    @staticmethod
    def _session_id(envelope: MessageEnvelope) -> str:
        identity = "|".join(
            [
                envelope.project_id,
                envelope.source,
                envelope.channel_id,
                envelope.conversation_id,
            ]
        )
        return f"gws_{hashlib.sha256(identity.encode('utf-8')).hexdigest()[:20]}"

    @staticmethod
    def _task_node(plan: dict[str, Any], task_id: str) -> dict[str, Any] | None:
        if not task_id:
            return None
        return next(
            (
                item
                for item in plan.get("nodes") or []
                if isinstance(item, dict) and _clean(item.get("id")) == task_id
            ),
            None,
        )

    @staticmethod
    def _roster_item(
        plan: dict[str, Any],
        *,
        roster_entry_id: str = "",
        worker_id: int = 0,
    ) -> dict[str, Any] | None:
        roster = [item for item in plan.get("team_roster") or [] if isinstance(item, dict)]
        if roster_entry_id:
            matched = next(
                (
                    item
                    for item in roster
                    if _clean(item.get("roster_entry_id")) == roster_entry_id
                ),
                None,
            )
            return matched
        if worker_id > 0:
            return next(
                (
                    item
                    for item in roster
                    if _positive_int(item.get("worker_id")) == worker_id
                ),
                None,
            )
        return None

    def _get_instance(self, envelope: MessageEnvelope, instance_id: str):
        try:
            return self.specialists.get_instance(
                project_path=envelope.project_path,
                instance_id=instance_id,
            )
        except (KeyError, ValueError):
            return None

    @staticmethod
    def _persisted_binding_matches_constraints(
        binding: dict[str, Any],
        *,
        instance_id: str,
        profile_id: str,
        roster_entry_id: str,
    ) -> bool:
        if instance_id and _clean(binding.get("specialist_instance_id")) != instance_id:
            return False
        if profile_id and _clean(binding.get("specialist_profile_id")) != profile_id:
            return False
        if roster_entry_id and _clean(binding.get("roster_entry_id")) != roster_entry_id:
            return False
        return True

    def _make_decision(
        self,
        envelope: MessageEnvelope,
        *,
        binding_source: str,
        decision_reason: str,
        instance=None,
        roster_entry_id: str = "",
        worker_id: int = 0,
        worker_name: str = "",
        worker_type: str = "",
        profile_id: str = "",
        legacy_compatibility: bool = False,
    ) -> BindingDecision:
        if instance is not None:
            profile_id = _clean(getattr(instance, "profile_id", "")) or profile_id
            roster_entry_id = (
                _clean(getattr(instance, "roster_entry_id", "")) or roster_entry_id
            )
            worker_id = _positive_int(getattr(instance, "legacy_worker_id", 0)) or worker_id
            worker_name = _clean(getattr(instance, "specialist_name", "")) or worker_name
            worker_type = _clean(getattr(instance, "specialist_type", "")) or worker_type
        decision = BindingDecision(
            decision_id=f"bd_{uuid.uuid4().hex}",
            message_id=envelope.message_id,
            project_id=envelope.project_id,
            project_path=envelope.project_path,
            channel_id=envelope.channel_id,
            conversation_id=envelope.conversation_id,
            session_id=self._session_id(envelope),
            binding_source=binding_source,
            decision_reason=decision_reason,
            resolution_status=(
                "legacy_compatibility" if legacy_compatibility else "resolved"
            ),
            created_at=utc_now_iso(),
            roster_entry_id=roster_entry_id or None,
            specialist_profile_id=profile_id or None,
            specialist_instance_id=(
                _clean(getattr(instance, "instance_id", "")) or None
            ),
            worker_id=worker_id or None,
            worker_name=worker_name or None,
            worker_type=worker_type or None,
        )
        binding_id, version = self.store.upsert_binding(envelope, decision)
        decision = replace(
            decision,
            binding_id=binding_id,
            binding_version=version,
        )
        self.store.record_decision(decision)
        return decision

    def current_binding(
        self,
        *,
        project_path: str,
        source: str,
        channel_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        return self.store.get_binding(
            project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
        )

    def rebind(
        self,
        *,
        project_path: str,
        source: str,
        channel_id: str,
        conversation_id: str,
        specialist_instance_id: str,
        expected_binding_version: int,
        actor_id: str = "user",
        reason: str = "",
    ) -> dict[str, Any]:
        current = self.current_binding(
            project_path=project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
        )
        if current is None:
            raise BindingNotFoundError("Conversation binding not found")
        clean_instance_id = _clean(specialist_instance_id)
        if not clean_instance_id:
            raise ValueError("specialist_instance_id is required")
        try:
            instance = self.specialists.get_instance(
                project_path=project_path,
                instance_id=clean_instance_id,
            )
        except (KeyError, ValueError) as exc:
            raise BindingResolutionError(
                f"Specialist instance is unavailable: {clean_instance_id}"
            ) from exc
        target = {
            "session_id": current.get("session_id"),
            "roster_entry_id": (
                _clean(getattr(instance, "roster_entry_id", ""))
                or current.get("roster_entry_id")
            ),
            "specialist_profile_id": _clean(getattr(instance, "profile_id", ""))
            or None,
            "specialist_instance_id": _clean(getattr(instance, "instance_id", ""))
            or None,
            "worker_id": _positive_int(getattr(instance, "legacy_worker_id", 0)) or None,
            "worker_name": _clean(getattr(instance, "specialist_name", "")) or None,
            "worker_type": _clean(getattr(instance, "specialist_type", "")) or None,
        }
        return self.store.rebind_binding(
            project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
            target=target,
            expected_version=expected_binding_version,
            actor_id=actor_id,
            reason=reason,
        )

    def revoke(
        self,
        *,
        project_path: str,
        source: str,
        channel_id: str,
        conversation_id: str,
        expected_binding_version: int,
        actor_id: str = "user",
        reason: str = "",
    ) -> dict[str, Any]:
        return self.store.revoke_binding(
            project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
            expected_version=expected_binding_version,
            actor_id=actor_id,
            reason=reason,
        )

    def resolve(self, envelope: MessageEnvelope) -> BindingDecision:
        from backend.services.mapcore.binding import is_marked

        requires_instance = is_marked(envelope.project_path)
        payload = envelope.payload
        plan = self.plan_loader(envelope.project_path)
        plan = plan if isinstance(plan, dict) else {}
        task_id = _clean(payload.get("task_id"))
        task_node = self._task_node(plan, task_id)

        explicit_instance_id = _clean(
            payload.get("specialist_instance_id")
            or payload.get("selected_specialist_instance_id")
        )
        explicit_profile_id = _clean(
            payload.get("specialist_profile_id")
            or payload.get("selected_specialist_profile_id")
        )
        explicit_roster_id = _clean(payload.get("selected_roster_entry_id"))
        explicit_worker_id = _positive_int(payload.get("worker_id"))

        node_instance_id = _clean((task_node or {}).get("selected_specialist_instance_id"))
        node_profile_id = _clean((task_node or {}).get("selected_specialist_profile_id"))
        node_roster_id = _clean((task_node or {}).get("selected_roster_entry_id"))
        node_worker_id = _positive_int((task_node or {}).get("selected_worker_id"))

        constrained_instance_id = explicit_instance_id or node_instance_id
        constrained_profile_id = explicit_profile_id or node_profile_id
        constrained_roster_id = explicit_roster_id or node_roster_id

        if explicit_instance_id:
            instance = self._get_instance(envelope, explicit_instance_id)
            if instance is None:
                raise BindingResolutionError(
                    f"Explicit Specialist instance is unavailable: {explicit_instance_id}"
                )
            if explicit_profile_id and _clean(instance.profile_id) != explicit_profile_id:
                raise BindingResolutionError(
                    "Explicit Specialist profile does not match the requested instance"
                )
            return self._make_decision(
                envelope,
                binding_source="explicit_instance",
                decision_reason="The request explicitly selected a Specialist instance.",
                instance=instance,
                roster_entry_id=explicit_roster_id,
            )

        current_binding = self.store.get_binding(
            envelope.project_path,
            source=envelope.source,
            channel_id=envelope.channel_id,
            conversation_id=envelope.conversation_id,
        )
        if current_binding and str(current_binding.get("status") or "active") == "revoked":
            raise BindingResolutionError(
                "Conversation binding is revoked; explicitly rebind it before sending more commands."
            )
        persisted = (
            current_binding
            if current_binding
            and str(current_binding.get("status") or "active") == "active"
            else None
        )
        if persisted and self._persisted_binding_matches_constraints(
            persisted,
            instance_id=constrained_instance_id,
            profile_id=constrained_profile_id,
            roster_entry_id=constrained_roster_id,
        ):
            persisted_instance_id = _clean(persisted.get("specialist_instance_id"))
            instance = (
                self._get_instance(envelope, persisted_instance_id)
                if persisted_instance_id
                else None
            )
            if instance is not None:
                return self._make_decision(
                    envelope,
                    binding_source="persisted_conversation",
                    decision_reason="The conversation already has an active binding.",
                    instance=instance,
                    roster_entry_id=_clean(persisted.get("roster_entry_id")),
                )

        if node_instance_id:
            instance = self._get_instance(envelope, node_instance_id)
            node_matches_explicit = bool(
                instance is not None
                and (
                    not explicit_roster_id
                    or _clean(getattr(instance, "roster_entry_id", ""))
                    == explicit_roster_id
                )
                and (
                    not explicit_profile_id
                    or _clean(getattr(instance, "profile_id", ""))
                    == explicit_profile_id
                )
                and (
                    not explicit_worker_id
                    or _positive_int(getattr(instance, "legacy_worker_id", 0))
                    == explicit_worker_id
                )
            )
            if node_matches_explicit:
                return self._make_decision(
                    envelope,
                    binding_source="task_node",
                    decision_reason="The task node selected a Specialist instance.",
                    instance=instance,
                    roster_entry_id=node_roster_id,
                )

        roster_entry_id = explicit_roster_id or node_roster_id
        worker_id = explicit_worker_id or node_worker_id
        roster = self._roster_item(
            plan,
            roster_entry_id=roster_entry_id,
            worker_id=worker_id,
        )
        if explicit_roster_id and roster is None:
            raise BindingResolutionError(
                f"Explicit roster entry is unavailable: {explicit_roster_id}"
            )
        if roster is not None:
            roster_entry_id = _clean(roster.get("roster_entry_id")) or roster_entry_id
            roster_worker_id = _positive_int(roster.get("worker_id"))
            roster_profile_id = _clean(roster.get("specialist_profile_id"))
            if explicit_worker_id and roster_worker_id and explicit_worker_id != roster_worker_id:
                raise BindingResolutionError(
                    "Explicit Worker does not match the selected roster entry"
                )
            if explicit_profile_id and roster_profile_id and explicit_profile_id != roster_profile_id:
                raise BindingResolutionError(
                    "Explicit Specialist profile does not match the selected roster entry"
                )
            roster_instance_id = _clean(roster.get("specialist_instance_id"))
            if roster_instance_id:
                instance = self._get_instance(envelope, roster_instance_id)
                if instance is not None:
                    return self._make_decision(
                        envelope,
                        binding_source="project_roster",
                        decision_reason="The project roster selected a Specialist instance.",
                        instance=instance,
                        roster_entry_id=roster_entry_id,
                    )
            worker_id = roster_worker_id or worker_id

        if worker_id > 0:
            worker = self.worker_registry.get_worker_record(worker_id)
            if worker is not None:
                try:
                    instance = self.legacy_bridge(
                        project_path=envelope.project_path,
                        worker_record=worker,
                        roster_entry_id=roster_entry_id or None,
                        task_id=task_id or None,
                    )
                except Exception as exc:
                    if requires_instance:
                        logger.warning("MapCore Specialist instance binding failed", exc_info=True)
                        raise BindingResolutionError(
                            "The project Specialist instance could not be bound. "
                            "Refresh the project team and retry; legacy Worker fallback is disabled."
                        ) from exc
                    instance = None
                if instance is not None:
                    return self._make_decision(
                        envelope,
                        binding_source="worker_bridge",
                        decision_reason=(
                            "The selected legacy Worker was materialized as a project Specialist instance."
                        ),
                        instance=instance,
                        roster_entry_id=roster_entry_id,
                    )
                if requires_instance:
                    raise BindingResolutionError(
                        "The project Specialist has no valid instance. "
                        "Refresh the project team before continuing."
                    )
                return self._make_decision(
                    envelope,
                    binding_source="legacy_worker",
                    decision_reason=(
                        "The request has an explicit Worker identity but the project cannot yet persist a Specialist instance."
                    ),
                    roster_entry_id=roster_entry_id,
                    worker_id=worker_id,
                    worker_name=_clean(getattr(worker, "worker_name", "")),
                    worker_type=_clean(getattr(worker, "worker_type", "")),
                    profile_id=explicit_profile_id or node_profile_id,
                    legacy_compatibility=True,
                )

        raise BindingResolutionError(
            "No deterministic Specialist binding was found for this message."
        )


binding_engine = BindingEngine()
