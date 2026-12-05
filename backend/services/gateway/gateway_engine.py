from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from backend.services.gateway.binding_engine import BindingEngine, binding_engine
from backend.services.gateway.domain import BindingDecision, MessageEnvelope
from backend.services.gateway.project_binding_store import (
    BindingVersionConflictError,
    ProjectBindingStore,
)
from backend.services.observer.observer_engine import (
    ObserverEngine,
    observer_engine,
)

_PRIVATE_RUNTIME_PAYLOAD_KEYS = frozenset({
    "_confirmed_execution_action",
    "_private_runtime_metadata",
})
_RUNTIME_DISPATCH_ONLY_PAYLOAD_KEYS = frozenset({"_confirmed_execution_action"})


@dataclass(frozen=True)
class PreparedGatewayCommand:
    envelope: MessageEnvelope
    binding: BindingDecision
    payload: dict[str, Any]


@dataclass(frozen=True)
class GatewayDispatchResult:
    envelope: MessageEnvelope
    binding: BindingDecision
    payload: dict[str, Any]
    handle: Any


class GatewayEngine:
    """Application Gateway that normalizes, binds, and dispatches commands."""

    def __init__(
        self,
        *,
        bindings: BindingEngine | None = None,
        store: ProjectBindingStore | None = None,
        observer: ObserverEngine | None = None,
    ) -> None:
        self.bindings = bindings or binding_engine
        self.store = store or self.bindings.store
        self.observer = observer or observer_engine

    @staticmethod
    def _observe_safely(callback, *args) -> None:
        try:
            callback(*args)
        except Exception:
            # Recording must never prevent the command from reaching its bound
            # Specialist. The append-only Gateway audit remains the fallback.
            pass

    @staticmethod
    def _observe_kwargs_safely(callback, **kwargs) -> None:
        try:
            callback(**kwargs)
        except Exception:
            pass

    @classmethod
    def _auditable_payload(cls, value: Any) -> Any:
        """Remove Runtime-only capabilities from persisted/observable payloads."""

        if isinstance(value, dict):
            return {
                key: cls._auditable_payload(item)
                for key, item in value.items()
                if key not in _PRIVATE_RUNTIME_PAYLOAD_KEYS
            }
        if isinstance(value, list):
            return [cls._auditable_payload(item) for item in value]
        if isinstance(value, tuple):
            return [cls._auditable_payload(item) for item in value]
        return value

    @staticmethod
    def _runtime_dispatch_only_payload(
        payload: dict[str, Any] | None,
    ) -> dict[str, Any]:
        source = payload if isinstance(payload, dict) else {}
        return {
            key: source[key]
            for key in _RUNTIME_DISPATCH_ONLY_PAYLOAD_KEYS
            if key in source
        }

    def _specialist_project_map_context(
        self,
        *,
        project_path: str,
        project_id: str,
        specialist_instance_id: str,
    ) -> tuple[dict[str, Any], str]:
        from backend.services.mapcore.binding import resolve
        bound = resolve(project_path)
        if bound:
            # Chat's Session-owned envelope supplies the goal once, with the
            # matching map revision and awareness cursor. No legacy fallback.
            return bound.goals().view(specialist_instance_id), ""
        empty_map: dict[str, Any] = {
            "schema": "syrbiogpt.observer.specialist-project-map.v1",
            "map_version": 0,
            "specialist_instance_id": specialist_instance_id,
            "direction": "",
            "milestones": [],
        }
        try:
            state = self.observer.state(project_path, project_id=project_id)
            specialist = dict(
                (state.get("specialists") or {}).get(specialist_instance_id) or {}
            )
            project_map = dict(specialist.get("project_map") or {})
        except Exception:
            project_map = {}
        normalized = dict(empty_map)
        from backend.services.observer.project_map_model import project_map_view, milestone_focused
        normalized.update(project_map_view(project_map))
        milestones = (
            normalized.get("milestones")
            if isinstance(normalized.get("milestones"), list)
            else []
        )
        normalized["milestones"] = milestones

        milestone_lines = []
        for item in milestones[:100]:
            item = item if isinstance(item, dict) else {"title": str(item or "")}
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            mark = "[x]" if str(item.get("status") or "").lower() == "completed" else "[ ]"
            milestone_id = str(item.get("milestone_id") or item.get("id") or "").strip()
            id_suffix = f" (id: {milestone_id})" if milestone_id else ""
            focus = " [Current focus]" if milestone_focused(item) else ""
            status = str(item.get("status") or "pending")
            milestone_lines.append(f"- {mark} {title}{id_suffix}{focus} [{status}]")
        milestone_text = "\n".join(milestone_lines) or "- No milestones defined yet."
        context = (
            "# Project Map for this Worker in this Project\n"
            f"Direction: {str(normalized.get('direction') or '').strip() or '(not defined)'}\n"
            f"Milestones:\n{milestone_text}\n"
            "Before every reply or action, review this map. Align the immediate work with the "
            "overall goal and focused unfinished goals; check completion against evidence. "
            "Suggest new goals only when needed; do not invent work after the overall goal is achieved. "
            "Do not silently claim a milestone is complete or silently rewrite the map. When the "
            "surrounding response contract requests a structured review, always provide it."
        )
        return normalized, context

    def prepare_command(
        self,
        payload: dict[str, Any],
        *,
        source: str,
        message_type: str,
        channel_id: str,
        conversation_id: str,
        actor_id: str = "user",
    ) -> PreparedGatewayCommand:
        command = self._auditable_payload(dict(payload or {}))
        project_path = str(
            command.get("current_folder")
            or command.get("project_path")
            or command.get("folder")
            or ""
        ).strip()
        if not project_path:
            raise ValueError("Gateway command requires a project path")
        clean_conversation_id = str(conversation_id or "").strip()
        if not clean_conversation_id:
            raise ValueError("Gateway command requires conversation_id")
        project_id = self.store.ensure_project_id(project_path)
        envelope = MessageEnvelope.create(
            source=source,
            message_type=message_type,
            project_id=project_id,
            project_path=project_path,
            channel_id=channel_id,
            conversation_id=clean_conversation_id,
            actor_id=actor_id,
            correlation_id=(str(command.get("correlation_id") or "").strip() or None),
            causation_id=(str(command.get("causation_id") or "").strip() or None),
            payload=command,
        )
        self.store.record_envelope(envelope)
        self._observe_safely(self.observer.observe_gateway_envelope, envelope)
        try:
            decision = self.bindings.resolve(envelope)
        except Exception as exc:
            self._observe_safely(
                self.observer.observe_binding_failure,
                envelope,
                exc,
            )
            raise
        self._observe_safely(
            self.observer.observe_binding_decision,
            envelope,
            decision,
        )

        canonical = dict(command)
        canonical["project_id"] = envelope.project_id
        canonical["gateway_session_id"] = decision.session_id
        if decision.roster_entry_id:
            canonical["selected_roster_entry_id"] = decision.roster_entry_id
        if decision.specialist_profile_id:
            canonical["specialist_profile_id"] = decision.specialist_profile_id
        if decision.specialist_instance_id:
            canonical["specialist_instance_id"] = decision.specialist_instance_id
            project_map, project_map_context = self._specialist_project_map_context(
                project_path=project_path,
                project_id=project_id,
                specialist_instance_id=decision.specialist_instance_id,
            )
            canonical["specialist_project_map"] = project_map
            canonical["specialist_project_map_context"] = project_map_context
        if decision.worker_id:
            canonical["worker_id"] = decision.worker_id
        if decision.worker_name:
            canonical["worker_name"] = decision.worker_name
        if decision.worker_type:
            canonical["worker_type"] = decision.worker_type
        canonical["binding_source"] = decision.binding_source
        canonical["_gateway_envelope"] = envelope.to_dict()
        canonical["_gateway_binding_decision"] = decision.to_dict()
        return PreparedGatewayCommand(
            envelope=envelope,
            binding=decision,
            payload=canonical,
        )

    def prepare_task_command(
        self,
        payload: dict[str, Any],
        *,
        source: str = "biolab.worker.execute_task",
        actor_id: str = "user",
    ) -> PreparedGatewayCommand:
        command = dict(payload or {})
        task_id = str(command.get("task_id") or "").strip()
        if not task_id:
            raise ValueError("Gateway task command requires task_id")
        conversation_id = str(
            command.get("conversation_id") or f"task:{task_id}"
        ).strip()
        return self.prepare_command(
            command,
            source=source,
            message_type="command.task.execute",
            channel_id="biolab.task",
            conversation_id=conversation_id,
            actor_id=actor_id,
        )

    def prepare_recovery_command(
        self,
        payload: dict[str, Any],
        *,
        actor_id: str = "user",
    ) -> PreparedGatewayCommand:
        """Prepare an explicitly authorized project-resume command.

        Recovery uses its own conversation namespace so the accepted binding is
        frozen into the durable command payload. A later rebind of a chat or task
        conversation cannot silently rewrite an already authorized recovery.
        """
        command = dict(payload or {})
        recovery = command.get("_recovery_authorization")
        recovery = recovery if isinstance(recovery, dict) else {}
        recovery_id = str(
            recovery.get("recovery_id") or command.get("recovery_id") or ""
        ).strip()
        task_id = str(command.get("task_id") or "").strip()
        if not recovery_id:
            raise ValueError("Gateway recovery command requires recovery_id")
        if not task_id:
            raise ValueError("Gateway recovery command requires task_id")
        return self.prepare_command(
            command,
            source="session.project_recovery",
            message_type="command.project.resume",
            channel_id="project.recovery",
            conversation_id=f"recovery:{recovery_id}",
            actor_id=actor_id,
        )

    def prepare_chat_command(
        self,
        payload: dict[str, Any],
        *,
        action: str = "send",
        actor_id: str = "user",
    ) -> PreparedGatewayCommand:
        command = dict(payload or {})
        roster_entry_id = str(
            command.get("selected_roster_entry_id")
            or command.get("roster_entry_id")
            or ""
        ).strip()
        worker_id = str(command.get("worker_id") or "").strip()
        conversation_id = str(
            command.get("conversation_id")
            or f"specialist:{roster_entry_id or worker_id}"
        ).strip()
        return self.prepare_command(
            command,
            source="biolab.worker.chat",
            message_type=f"command.specialist_chat.{str(action or 'send').strip()}",
            channel_id="biolab.specialist_chat",
            conversation_id=conversation_id,
            actor_id=actor_id,
        )

    def prepare_execution_session_command(
        self,
        payload: dict[str, Any],
        *,
        action: str,
        execution_session_id: str | None = None,
        actor_id: str = "user",
    ) -> PreparedGatewayCommand:
        command = dict(payload or {})
        session_id = str(
            execution_session_id
            or command.get("execution_session_id")
            or command.get("session_id")
            or ""
        ).strip()
        if not session_id:
            roster_entry_id = str(
                command.get("selected_roster_entry_id")
                or command.get("roster_entry_id")
                or command.get("worker_id")
                or "new"
            ).strip()
            session_id = f"new:{roster_entry_id}"
        return self.prepare_command(
            command,
            source="biolab.execution_session",
            message_type=f"command.execution_session.{str(action or '').strip()}",
            channel_id="biolab.execution_session",
            conversation_id=f"execution:{session_id}",
            actor_id=actor_id,
        )

    def prepare_package_command(
        self,
        payload: dict[str, Any],
        *,
        action: str,
        actor_id: str = "user",
    ) -> PreparedGatewayCommand:
        command = dict(payload or {})
        roster_entry_id = str(
            command.get("selected_roster_entry_id")
            or command.get("roster_entry_id")
            or ""
        ).strip()
        worker_id = str(command.get("worker_id") or "").strip()
        mode = str(command.get("mode") or "package-manager").strip()
        conversation_id = str(
            command.get("conversation_id")
            or f"package:{roster_entry_id or worker_id}:{mode}"
        ).strip()
        clean_action = str(action or "").strip()
        if not clean_action:
            raise ValueError("Gateway package command requires action")
        return self.prepare_command(
            command,
            source="biolab.package_manager",
            message_type=f"command.package_manager.{clean_action}",
            channel_id="biolab.package_manager",
            conversation_id=conversation_id,
            actor_id=actor_id,
        )

    def prepare_aichat_command(
        self,
        payload: dict[str, Any],
        *,
        action: str = "send",
        actor_id: str = "user",
    ) -> PreparedGatewayCommand:
        command = dict(payload or {})
        chat_id = str(
            command.get("chat_id")
            or command.get("chatId")
            or command.get("conversation_id")
            or ""
        ).strip()
        if not chat_id:
            raise ValueError("Gateway AIChat command requires chat_id")
        clean_action = str(action or "send").strip() or "send"
        conversation_id = str(
            command.get("conversation_id") or f"aichat:{chat_id}"
        ).strip()
        return self.prepare_command(
            command,
            source="aichat",
            message_type=f"command.aichat.{clean_action}",
            channel_id="aichat.main",
            conversation_id=conversation_id,
            actor_id=actor_id,
        )

    def current_binding(
        self,
        *,
        project_path: str,
        source: str,
        channel_id: str,
        conversation_id: str,
    ) -> dict[str, Any] | None:
        return self.bindings.current_binding(
            project_path=project_path,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
        )

    def binding_history(
        self,
        *,
        project_path: str,
        binding_id: str | None = None,
        source: str | None = None,
        channel_id: str | None = None,
        conversation_id: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        return self.store.list_binding_history(
            project_path,
            binding_id=binding_id,
            source=source,
            channel_id=channel_id,
            conversation_id=conversation_id,
            limit=limit,
        )

    def rebind_binding(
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
        project_id = self.store.ensure_project_id(project_path)
        try:
            result = self.bindings.rebind(
                project_path=project_path,
                source=source,
                channel_id=channel_id,
                conversation_id=conversation_id,
                specialist_instance_id=specialist_instance_id,
                expected_binding_version=expected_binding_version,
                actor_id=actor_id,
                reason=reason,
            )
        except BindingVersionConflictError as exc:
            self._observe_kwargs_safely(
                self.observer.observe_binding_conflict,
                project_id=project_id,
                project_path=project_path,
                source=source,
                channel_id=channel_id,
                conversation_id=conversation_id,
                expected_version=exc.expected_version,
                actual_version=exc.actual_version,
                actor_id=actor_id,
            )
            raise
        if result.get("changed"):
            self._observe_kwargs_safely(
                self.observer.observe_binding_rebound,
                project_id=project_id,
                project_path=project_path,
                result=result,
                actor_id=actor_id,
                reason=reason,
            )
        return {"project_id": project_id, **result}

    def revoke_binding(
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
        project_id = self.store.ensure_project_id(project_path)
        try:
            result = self.bindings.revoke(
                project_path=project_path,
                source=source,
                channel_id=channel_id,
                conversation_id=conversation_id,
                expected_binding_version=expected_binding_version,
                actor_id=actor_id,
                reason=reason,
            )
        except BindingVersionConflictError as exc:
            self._observe_kwargs_safely(
                self.observer.observe_binding_conflict,
                project_id=project_id,
                project_path=project_path,
                source=source,
                channel_id=channel_id,
                conversation_id=conversation_id,
                expected_version=exc.expected_version,
                actual_version=exc.actual_version,
                actor_id=actor_id,
            )
            raise
        if result.get("changed"):
            self._observe_kwargs_safely(
                self.observer.observe_binding_revoked,
                project_id=project_id,
                project_path=project_path,
                result=result,
                actor_id=actor_id,
                reason=reason,
            )
        return {"project_id": project_id, **result}

    def dispatch_task_command(
        self,
        payload: dict[str, Any],
        *,
        handler: Callable[[dict[str, Any]], Any],
        dispatcher: Callable[[Callable[[dict[str, Any]], Any], dict[str, Any]], Any],
        source: str = "biolab.worker.execute_task",
        actor_id: str = "user",
    ) -> GatewayDispatchResult:
        runtime_private = self._runtime_dispatch_only_payload(payload)
        prepared = self.prepare_task_command(
            payload,
            source=source,
            actor_id=actor_id,
        )
        runtime_payload = dict(prepared.payload)
        runtime_payload.update(runtime_private)
        handle = dispatcher(handler, runtime_payload)
        observe_task_queued = getattr(self.observer, "observe_task_queued", None)
        if callable(observe_task_queued):
            self._observe_kwargs_safely(
                observe_task_queued,
                envelope=prepared.envelope,
                decision=prepared.binding,
                dispatch_id=str(getattr(handle, "id", "") or "unknown"),
                reused=bool(getattr(handle, "reused", False)),
            )
        return GatewayDispatchResult(
            envelope=prepared.envelope,
            binding=prepared.binding,
            payload=prepared.payload,
            handle=handle,
        )

    def dispatch_recovery_command(
        self,
        payload: dict[str, Any],
        *,
        handler: Callable[[dict[str, Any]], Any],
        dispatcher: Callable[[Callable[[dict[str, Any]], Any], dict[str, Any]], Any],
        actor_id: str = "user",
    ) -> GatewayDispatchResult:
        prepared = self.prepare_recovery_command(payload, actor_id=actor_id)
        handle = dispatcher(handler, prepared.payload)
        observe_task_queued = getattr(self.observer, "observe_task_queued", None)
        if callable(observe_task_queued):
            self._observe_kwargs_safely(
                observe_task_queued,
                envelope=prepared.envelope,
                decision=prepared.binding,
                dispatch_id=str(getattr(handle, "id", "") or "unknown"),
                reused=bool(getattr(handle, "reused", False)),
            )
        return GatewayDispatchResult(
            envelope=prepared.envelope,
            binding=prepared.binding,
            payload=prepared.payload,
            handle=handle,
        )


worker_gateway = GatewayEngine()
