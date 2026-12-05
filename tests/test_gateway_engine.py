from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from backend.services.gateway.binding_engine import (
    BindingEngine,
    BindingResolutionError,
)
from backend.services.gateway.domain import MessageEnvelope
from backend.services.gateway.gateway_engine import GatewayEngine
from backend.services.gateway.project_binding_store import (
    BindingVersionConflictError,
    ProjectBindingStore,
)


def _instance(instance_id: str, *, roster_entry_id: str):
    return SimpleNamespace(
        instance_id=instance_id,
        profile_id="sp_legacy_229",
        roster_entry_id=roster_entry_id,
        legacy_worker_id=229,
        specialist_name="Robin",
        specialist_type="Bioinformatics",
    )


class _Specialists:
    def __init__(self, *instances):
        self.instances = {item.instance_id: item for item in instances}

    def get_instance(self, *, project_path, instance_id):
        del project_path
        instance = self.instances.get(instance_id)
        if instance is None:
            raise KeyError(instance_id)
        return instance


class _Workers:
    @staticmethod
    def get_worker_record(worker_id):
        if int(worker_id or 0) != 229:
            return None
        return SimpleNamespace(
            id=229,
            worker_name="Robin",
            worker_type="Bioinformatics",
        )


def _envelope(store, project, payload, *, conversation_id="task:task_1"):
    return MessageEnvelope.create(
        source="biolab.worker.execute_task",
        message_type="command.task.execute",
        project_id=store.ensure_project_id(str(project)),
        project_path=str(project),
        channel_id="biolab.task",
        conversation_id=conversation_id,
        actor_id="user",
        payload=payload,
    )


def _engine(project, plan, *instances):
    store = ProjectBindingStore()
    return BindingEngine(
        store=store,
        specialist_service=_Specialists(*instances),
        worker_registry=_Workers,
        plan_loader=lambda _path: plan,
        legacy_bridge=lambda **_kwargs: None,
    ), store


def test_explicit_instance_wins_and_is_persisted(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    first = _instance("spi_1111111111111111", roster_entry_id="slot-a")
    engine, store = _engine(project, {}, first)
    envelope = _envelope(
        store,
        project,
        {
            "task_id": "task_1",
            "specialist_instance_id": first.instance_id,
            "specialist_profile_id": first.profile_id,
        },
    )

    decision = engine.resolve(envelope)

    assert decision.specialist_instance_id == first.instance_id
    assert decision.binding_source == "explicit_instance"
    assert decision.resolution_status == "resolved"
    assert store.find_binding(
        str(project),
        source=envelope.source,
        channel_id=envelope.channel_id,
        conversation_id=envelope.conversation_id,
    )["specialist_instance_id"] == first.instance_id
    assert store.decisions_file(str(project)).is_file()


def test_persisted_conversation_binding_is_reused(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    first = _instance("spi_1111111111111111", roster_entry_id="slot-a")
    engine, store = _engine(project, {}, first)
    initial = _envelope(
        store,
        project,
        {"task_id": "task_1", "specialist_instance_id": first.instance_id},
        conversation_id="chat:one",
    )
    engine.resolve(initial)

    follow_up = _envelope(
        store,
        project,
        {"task_id": "task_2"},
        conversation_id="chat:one",
    )
    decision = engine.resolve(follow_up)

    assert decision.specialist_instance_id == first.instance_id
    assert decision.binding_source == "persisted_conversation"
    assert decision.binding_version == 1


def test_task_roster_constraint_replaces_stale_conversation_binding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    first = _instance("spi_1111111111111111", roster_entry_id="slot-a")
    second = _instance("spi_2222222222222222", roster_entry_id="slot-b")
    plan = {
        "team_roster": [
            {
                "roster_entry_id": "slot-b",
                "specialist_instance_id": second.instance_id,
                "specialist_profile_id": second.profile_id,
            }
        ],
        "nodes": [
            {
                "id": "task_2",
                "selected_roster_entry_id": "slot-b",
                "selected_specialist_instance_id": second.instance_id,
            }
        ],
    }
    engine, store = _engine(project, plan, first, second)
    engine.resolve(
        _envelope(
            store,
            project,
            {"task_id": "task_1", "specialist_instance_id": first.instance_id},
            conversation_id="project:main",
        )
    )

    decision = engine.resolve(
        _envelope(
            store,
            project,
            {"task_id": "task_2", "selected_roster_entry_id": "slot-b"},
            conversation_id="project:main",
        )
    )

    assert decision.specialist_instance_id == second.instance_id
    assert decision.binding_source == "task_node"


def test_explicit_roster_rejects_conflicting_worker(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    plan = {
        "team_roster": [
            {
                "roster_entry_id": "slot-a",
                "worker_id": 229,
            }
        ]
    }
    engine, store = _engine(project, plan)

    with pytest.raises(BindingResolutionError, match="does not match"):
        engine.resolve(
            _envelope(
                store,
                project,
                {
                    "task_id": "task_1",
                    "selected_roster_entry_id": "slot-a",
                    "worker_id": 230,
                },
            )
        )


def test_binding_engine_refuses_to_guess(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    engine, store = _engine(project, {})

    with pytest.raises(BindingResolutionError, match="No deterministic"):
        engine.resolve(_envelope(store, project, {"task_id": "task_1"}))


def test_gateway_dispatch_embeds_envelope_and_binding_in_durable_payload(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_3333333333333333", roster_entry_id="slot-c")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)
    captured = {}

    def handler(payload):
        return payload

    def dispatcher(actual_handler, payload):
        captured["handler"] = actual_handler
        captured["payload"] = payload
        return SimpleNamespace(id="dispatch-1", reused=False)

    result = gateway.dispatch_task_command(
        {
            "task_id": "task_3",
            "current_folder": str(project),
            "worker_id": 229,
            "specialist_instance_id": instance.instance_id,
        },
        handler=handler,
        dispatcher=dispatcher,
    )

    assert result.handle.id == "dispatch-1"
    assert captured["handler"] is handler
    assert captured["payload"]["specialist_instance_id"] == instance.instance_id
    assert captured["payload"]["_gateway_envelope"]["message_id"].startswith("msg_")
    assert captured["payload"]["_gateway_binding_decision"][
        "specialist_instance_id"
    ] == instance.instance_id
    messages = store.messages_file(str(project)).read_text(encoding="utf-8").splitlines()
    assert len(messages) == 1
    assert json.loads(messages[0])["message_type"] == "command.task.execute"
    observed_task = gateway.observer.task(str(project), "task_3")
    assert observed_task["status"] == "queued"
    assert observed_task["dispatch_id"] == "dispatch-1"
    assert observed_task["specialist_instance_id"] == instance.instance_id


def test_gateway_keeps_runtime_capability_out_of_envelope_and_jsonl(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_3131313131313131", roster_entry_id="slot-private")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)
    private_token = "runtime-capability-must-not-be-audited"
    captured: dict[str, object] = {}

    def handler(payload):
        authorization = payload["_confirmed_execution_action"]
        captured["handler_token"] = authorization["token"]
        return {"verified": True}

    def dispatcher(actual_handler, payload):
        captured["dispatch_payload"] = payload
        captured["handler_result"] = actual_handler(payload)
        return SimpleNamespace(id="dispatch-private", reused=False)

    result = gateway.dispatch_task_command(
        {
            "task_id": "act_private",
            "current_folder": str(project),
            "worker_id": 229,
            "specialist_instance_id": instance.instance_id,
            "_confirmed_execution_action": {
                "execution_session_id": "ses_private",
                "action_id": "act_private",
                "action_version": 1,
                "notebook_hash": "hash-private",
                "token": private_token,
            },
            "nested": {
                "_private_runtime_metadata": {"token": private_token},
            },
        },
        handler=handler,
        dispatcher=dispatcher,
    )

    dispatch_payload = captured["dispatch_payload"]
    assert dispatch_payload["_confirmed_execution_action"]["token"] == private_token
    assert captured["handler_token"] == private_token
    assert captured["handler_result"] == {"verified": True}

    envelope_json = json.dumps(result.envelope.to_dict())
    result_payload_json = json.dumps(result.payload)
    messages_jsonl = store.messages_file(str(project)).read_text(encoding="utf-8")
    observer_json = json.dumps(gateway.observer.state(str(project)))
    for auditable_text in (
        envelope_json,
        result_payload_json,
        messages_jsonl,
        observer_json,
    ):
        assert private_token not in auditable_text
        assert "_confirmed_execution_action" not in auditable_text
        assert "_private_runtime_metadata" not in auditable_text


def test_gateway_injects_the_bound_workers_project_map_into_every_command(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_8888888888888888", roster_entry_id="slot-map")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)
    gateway.observer.set_project_map(
        project_path=str(project),
        specialist_instance_id=instance.instance_id,
        direction="Understand the tumor microenvironment",
        phase="Data understanding",
        milestones=[
            {
                "milestone_id": "mil_inventory",
                "title": "Inventory samples",
                "status": "in_progress",
            },
            {
                "milestone_id": "mil_groups",
                "title": "Confirm groups",
                "status": "pending",
            },
        ],
        current_task="Confirm groups",
        next_step="Prepare the analysis design",
        expected_map_version=0,
    )
    gateway.observer.review_specialist_project_map(
        project_path=str(project),
        specialist_instance_id=instance.instance_id,
        expected_map_version=1,
        review={
            "completed_milestones": [
                {
                    "milestone_id": "mil_inventory",
                    "evidence": ["outputs/inventory.csv"],
                }
            ]
        },
    )
    gateway.observer.accept_project_map_milestone(
        project_path=str(project),
        specialist_instance_id=instance.instance_id,
        milestone_id="mil_inventory",
        expected_map_version=2,
        actor_id="owner",
    )

    prepared = gateway.prepare_chat_command(
        {
            "current_folder": str(project),
            "worker_id": 229,
            "selected_roster_entry_id": "slot-map",
            "specialist_instance_id": instance.instance_id,
        },
        action="send",
    )

    assert "current_task" not in prepared.payload["specialist_project_map"]
    assert "phase" not in prepared.payload["specialist_project_map"]
    assert "next_step" not in prepared.payload["specialist_project_map"]
    assert prepared.payload["specialist_project_map"]["milestones"][0]["focused"] is False
    context = prepared.payload["specialist_project_map_context"]
    assert "Understand the tumor microenvironment" in context
    assert "[x] Inventory samples" in context
    assert "[ ] Confirm groups" in context
    assert "Before every reply or action" in context


def test_gateway_recovery_command_freezes_authorized_binding_in_dispatch_payload(
    tmp_path,
):
    project = tmp_path / "project"
    project.mkdir()
    first = _instance("spi_5555555555555555", roster_entry_id="slot-recovery")
    second = _instance("spi_6666666666666666", roster_entry_id="slot-recovery-2")
    engine, store = _engine(project, {}, first, second)
    gateway = GatewayEngine(bindings=engine, store=store)
    captured = {}

    def dispatcher(handler, payload):
        captured["handler"] = handler
        captured["payload"] = payload
        return SimpleNamespace(id="dispatch-recovery", reused=False)

    result = gateway.dispatch_recovery_command(
        {
            "task_id": "task_recovery",
            "instruction": "Continue from the accepted checkpoint.",
            "worker_type": first.specialist_type,
            "current_folder": str(project),
            "specialist_instance_id": first.instance_id,
            "_recovery_authorization": {
                "recovery_id": "rec_gateway",
                "authorization_id": "raz_gateway",
                "binding_snapshot": {
                    "specialist_instance_id": first.instance_id,
                    "binding_version": 1,
                },
            },
        },
        handler=lambda payload: payload,
        dispatcher=dispatcher,
    )

    assert result.envelope.message_type == "command.project.resume"
    assert result.envelope.source == "session.project_recovery"
    assert result.binding.specialist_instance_id == first.instance_id
    assert captured["payload"]["_recovery_authorization"]["binding_snapshot"][
        "specialist_instance_id"
    ] == first.instance_id

    gateway.rebind_binding(
        project_path=str(project),
        source="session.project_recovery",
        channel_id="project.recovery",
        conversation_id="recovery:rec_gateway",
        specialist_instance_id=second.instance_id,
        expected_binding_version=1,
    )

    assert captured["payload"]["specialist_instance_id"] == first.instance_id
    assert captured["payload"]["_gateway_binding_decision"][
        "specialist_instance_id"
    ] == first.instance_id


def test_chat_commands_reuse_the_same_specialist_binding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_4444444444444444", roster_entry_id="slot-chat")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)

    sent = gateway.prepare_chat_command(
        {
            "current_folder": str(project),
            "worker_id": 229,
            "selected_roster_entry_id": "slot-chat",
            "specialist_instance_id": instance.instance_id,
        },
        action="send",
    )
    cleared = gateway.prepare_chat_command(
        {
            "current_folder": str(project),
            "worker_id": 229,
            "selected_roster_entry_id": "slot-chat",
        },
        action="clear",
    )

    assert sent.envelope.message_type == "command.specialist_chat.send"
    assert cleared.envelope.message_type == "command.specialist_chat.clear"
    assert sent.envelope.conversation_id == cleared.envelope.conversation_id
    assert sent.binding.specialist_instance_id == instance.instance_id
    assert cleared.binding.specialist_instance_id == instance.instance_id
    assert cleared.binding.binding_source == "persisted_conversation"
    assert cleared.binding.binding_version == 1


def test_execution_session_commands_keep_one_runtime_identity(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_5555555555555555", roster_entry_id="slot-session")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)

    created = gateway.prepare_execution_session_command(
        {
            "current_folder": str(project),
            "worker_id": 229,
            "selected_roster_entry_id": "slot-session",
            "specialist_instance_id": instance.instance_id,
        },
        action="create",
        execution_session_id="sess-7",
    )
    restarted = gateway.prepare_execution_session_command(
        {
            "current_folder": str(project),
            "worker_id": 229,
            "selected_roster_entry_id": "slot-session",
        },
        action="restart",
        execution_session_id="sess-7",
    )

    assert created.envelope.channel_id == "biolab.execution_session"
    assert created.envelope.message_type == "command.execution_session.create"
    assert restarted.envelope.message_type == "command.execution_session.restart"
    assert created.envelope.conversation_id == "execution:sess-7"
    assert restarted.envelope.conversation_id == created.envelope.conversation_id
    assert restarted.binding.specialist_instance_id == instance.instance_id
    assert restarted.binding.binding_source == "persisted_conversation"
    assert restarted.payload["_gateway_binding_decision"][
        "specialist_instance_id"
    ] == instance.instance_id


def test_package_commands_reuse_project_specialist_binding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_6666666666666666", roster_entry_id="slot-package")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)

    install = gateway.prepare_package_command(
        {
            "current_folder": str(project),
            "worker_id": 229,
            "selected_roster_entry_id": "slot-package",
            "specialist_instance_id": instance.instance_id,
            "mode": "package-manager",
        },
        action="install",
    )
    follow_up = gateway.prepare_package_command(
        {
            "current_folder": str(project),
            "worker_id": 229,
            "selected_roster_entry_id": "slot-package",
            "mode": "package-manager",
        },
        action="agent_turn",
    )

    assert install.envelope.channel_id == "biolab.package_manager"
    assert install.envelope.message_type == "command.package_manager.install"
    assert follow_up.envelope.message_type == "command.package_manager.agent_turn"
    assert follow_up.envelope.conversation_id == install.envelope.conversation_id
    assert follow_up.binding.specialist_instance_id == instance.instance_id
    assert follow_up.binding.binding_source == "persisted_conversation"


def test_aichat_commands_keep_one_gateway_session_and_specialist(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_7777777777777777", roster_entry_id="slot-aichat")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)

    sent = gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(project),
            "worker_id": 229,
            "specialist_instance_id": instance.instance_id,
        },
        action="send",
    )
    cleared = gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(project),
            "worker_id": 229,
        },
        action="clear",
    )

    assert sent.envelope.source == "aichat"
    assert sent.envelope.channel_id == "aichat.main"
    assert sent.envelope.conversation_id == "aichat:7"
    assert sent.envelope.message_type == "command.aichat.send"
    assert cleared.envelope.message_type == "command.aichat.clear"
    assert cleared.binding.session_id == sent.binding.session_id
    assert cleared.binding.specialist_instance_id == instance.instance_id
    assert cleared.binding.binding_source == "persisted_conversation"


def test_manual_rebind_changes_only_future_messages_and_keeps_history(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    first = _instance("spi_1111111111111111", roster_entry_id="slot-a")
    second = _instance("spi_2222222222222222", roster_entry_id="slot-b")
    engine, store = _engine(project, {}, first, second)
    gateway = GatewayEngine(bindings=engine, store=store)

    original = gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(project),
            "worker_id": 229,
            "specialist_instance_id": first.instance_id,
        }
    )
    result = gateway.rebind_binding(
        project_path=str(project),
        source="aichat",
        channel_id="aichat.main",
        conversation_id="aichat:7",
        specialist_instance_id=second.instance_id,
        expected_binding_version=original.binding.binding_version,
        actor_id="user-1",
        reason="Switch analyst",
    )
    follow_up = gateway.prepare_aichat_command(
        {"chat_id": 7, "current_folder": str(project), "worker_id": 229}
    )

    assert original.binding.specialist_instance_id == first.instance_id
    assert result["changed"] is True
    assert result["binding"]["binding_version"] == 2
    assert result["binding"]["specialist_instance_id"] == second.instance_id
    assert follow_up.binding.specialist_instance_id == second.instance_id
    assert follow_up.binding.binding_version == 2
    history = gateway.binding_history(
        project_path=str(project),
        source="aichat",
        channel_id="aichat.main",
        conversation_id="aichat:7",
    )
    assert [row["event_type"] for row in history] == [
        "binding.created",
        "binding.superseded",
        "binding.rebound",
    ]
    assert history[-1]["actor_id"] == "user-1"


def test_revoked_binding_blocks_implicit_routing_until_explicit_rebind(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_7777777777777777", roster_entry_id="slot-aichat")
    engine, store = _engine(project, {}, instance)
    gateway = GatewayEngine(bindings=engine, store=store)
    prepared = gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(project),
            "worker_id": 229,
            "specialist_instance_id": instance.instance_id,
        }
    )

    revoked = gateway.revoke_binding(
        project_path=str(project),
        source="aichat",
        channel_id="aichat.main",
        conversation_id="aichat:7",
        expected_binding_version=prepared.binding.binding_version,
        actor_id="user-1",
        reason="Pause this conversation",
    )

    assert revoked["binding"]["status"] == "revoked"
    assert revoked["binding"]["binding_version"] == 2
    with pytest.raises(BindingResolutionError, match="revoked"):
        gateway.prepare_aichat_command(
            {"chat_id": 7, "current_folder": str(project), "worker_id": 229}
        )


def test_stale_rebind_is_rejected_without_overwriting_current_binding(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    first = _instance("spi_1111111111111111", roster_entry_id="slot-a")
    second = _instance("spi_2222222222222222", roster_entry_id="slot-b")
    engine, store = _engine(project, {}, first, second)
    gateway = GatewayEngine(bindings=engine, store=store)
    prepared = gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(project),
            "worker_id": 229,
            "specialist_instance_id": first.instance_id,
        }
    )

    with pytest.raises(BindingVersionConflictError) as exc_info:
        gateway.rebind_binding(
            project_path=str(project),
            source="aichat",
            channel_id="aichat.main",
            conversation_id="aichat:7",
            specialist_instance_id=second.instance_id,
            expected_binding_version=prepared.binding.binding_version + 5,
        )

    assert exc_info.value.actual_version == 1
    current = gateway.current_binding(
        project_path=str(project),
        source="aichat",
        channel_id="aichat.main",
        conversation_id="aichat:7",
    )
    assert current["specialist_instance_id"] == first.instance_id
    assert current["binding_version"] == 1


def test_concurrent_rebind_allows_only_one_expected_version_writer(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    first = _instance("spi_1111111111111111", roster_entry_id="slot-a")
    second = _instance("spi_2222222222222222", roster_entry_id="slot-b")
    third = _instance("spi_3333333333333333", roster_entry_id="slot-c")
    engine, store = _engine(project, {}, first, second, third)
    gateway = GatewayEngine(bindings=engine, store=store)
    prepared = gateway.prepare_aichat_command(
        {
            "chat_id": 7,
            "current_folder": str(project),
            "worker_id": 229,
            "specialist_instance_id": first.instance_id,
        }
    )

    def attempt(instance_id):
        try:
            result = gateway.rebind_binding(
                project_path=str(project),
                source="aichat",
                channel_id="aichat.main",
                conversation_id="aichat:7",
                specialist_instance_id=instance_id,
                expected_binding_version=prepared.binding.binding_version,
            )
            return "updated", result["binding"]["specialist_instance_id"]
        except BindingVersionConflictError as exc:
            return "conflict", exc.actual_version

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(attempt, [second.instance_id, third.instance_id]))

    assert sorted(item[0] for item in outcomes) == ["conflict", "updated"]
    assert next(item[1] for item in outcomes if item[0] == "conflict") == 2
    current = gateway.current_binding(
        project_path=str(project),
        source="aichat",
        channel_id="aichat.main",
        conversation_id="aichat:7",
    )
    assert current["binding_version"] == 2
    assert current["specialist_instance_id"] in {
        second.instance_id,
        third.instance_id,
    }


def test_existing_v1_binding_is_imported_without_version_inflation(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    instance = _instance("spi_7777777777777777", roster_entry_id="slot-aichat")
    engine, store = _engine(project, {}, instance)
    project_id = store.ensure_project_id(str(project))
    binding_id = store._binding_id(
        project_id=project_id,
        source="aichat",
        channel_id="aichat.main",
        conversation_id="aichat:7",
    )
    store.bindings_file(str(project)).write_text(
        json.dumps(
            {
                "schema": "syrbiogpt.gateway.bindings.v1",
                "project_id": project_id,
                "revision": 5,
                "bindings": [
                    {
                        "schema": "syrbiogpt.gateway.binding.v1",
                        "binding_id": binding_id,
                        "binding_version": 5,
                        "status": "active",
                        "project_id": project_id,
                        "source": "aichat",
                        "channel_id": "aichat.main",
                        "conversation_id": "aichat:7",
                        "session_id": "gws_existing",
                        "roster_entry_id": "slot-aichat",
                        "specialist_profile_id": instance.profile_id,
                        "specialist_instance_id": instance.instance_id,
                        "worker_id": 229,
                        "worker_name": "Robin",
                        "worker_type": "Bioinformatics",
                        "binding_source": "explicit_instance",
                        "created_at": "2026-01-01T00:00:00Z",
                        "updated_at": "2026-01-01T00:00:00Z",
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    gateway = GatewayEngine(bindings=engine, store=store)

    prepared = gateway.prepare_aichat_command(
        {"chat_id": 7, "current_folder": str(project), "worker_id": 229}
    )

    assert prepared.binding.specialist_instance_id == instance.instance_id
    assert prepared.binding.binding_version == 5
    history = gateway.binding_history(
        project_path=str(project),
        binding_id=binding_id,
    )
    assert [row["event_type"] for row in history] == ["binding.imported"]
