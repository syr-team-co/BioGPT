"""Real MapCore roster -> instance -> Gateway -> chat reset regression tests."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import create
from test_mapcore_team_binding import client, request, task_records

from backend.routes import worker_routes as routes
from backend.services.gateway.binding_engine import BindingEngine, BindingResolutionError
from backend.services.gateway.gateway_engine import GatewayEngine
from backend.services.gateway.domain import MessageEnvelope
from backend.services.mapcore.binding import resolve
from backend.services.mapcore.store import MapCoreConflict
from backend.services.mapcore import views
from backend.services.mapcore.project_bootstrap import install
from backend.services.session.mapcore_session_store import SessionStore
from backend.services.specialist import legacy_binding_bridge_service as bridge
from backend.services.specialist.domain import SpecialistProfile
from backend.services.specialist.specialist_system_service import SpecialistSystemService


@pytest.fixture
def chat(live, monkeypatch):
    root, commands = live
    create(commands)
    api = client(monkeypatch)
    install(api.application)
    added = api.post('/api/worker/bind_team', json=request(root))
    assert added.status_code == 200, added.json
    slot = added.json['data']['team_roster'][0]['roster_entry_id']
    worker = SimpleNamespace(id=242, worker_name='CliExpert', worker_type='python',
                             persona_prompt='Clinical analyst')
    profile = SpecialistProfile('sp_legacy_242', 'CliExpert', 'python',
                                'Clinical analyst', legacy_worker_id=242)
    system = SpecialistSystemService(
        profile_registry=SimpleNamespace(
            get_profile=lambda pid: profile if pid == profile.profile_id else None,
            materialize_instance_workspace=lambda p, path: Path(path, 'SOUL.md').write_text(p.persona_prompt),
            record_sync_receipt=lambda *a, **kw: None,
        ),
        context_service=SimpleNamespace(initialize_instance=lambda *a: None),
    )
    monkeypatch.setattr(bridge, '_get_specialist_system', lambda: system)
    engine = BindingEngine(specialist_service=system,
                           worker_registry=SimpleNamespace(get_worker_record=lambda wid: worker if wid == 242 else None))
    gateway = GatewayEngine(bindings=engine, observer=SimpleNamespace(
        observe_gateway_envelope=lambda *a: None,
        observe_binding_failure=lambda *a: None,
        observe_binding_decision=lambda *a: None,
    ))
    monkeypatch.setattr(routes, 'worker_gateway', gateway)
    monkeypatch.setattr(routes, '_resolve_worker_persona_for_chat', lambda **kw: (worker, worker.persona_prompt, slot))
    monkeypatch.setattr(routes, 'redis_client', None)
    monkeypatch.setattr(routes.specialist_chat_run_service, 'find_active', lambda *a, **kw: None)
    payload = {'folder': root, 'worker_id': 242, 'worker_type': 'python',
               'roster_entry_id': slot, 'selected_roster_entry_id': slot}
    return SimpleNamespace(root=root, api=api, bound=resolve(root), slot=slot,
                           worker=worker, system=system, gateway=gateway, payload=payload)


def seed_history(chat, slot=None):
    slot = slot or chat.slot
    routes._append_worker_chat_message(chat.root, 'python',
        {'role': 'boss', 'content': 'Keep this conversation', 'timestamp': 1},
        worker_id=242, roster_entry_id=slot)
    return Path(routes.worker_chat_history_path(chat.root, 'python', worker_id=242, roster_entry_id=slot))


def test_add_chat_clear_and_chat_again_share_instance_without_changing_tasks(chat, monkeypatch):
    def forbidden(*a, **kw):
        raise AssertionError('MapCore must not save a legacy plan')
    monkeypatch.setattr(bridge, 'save_plan_json', forbidden)
    before = task_records(chat.bound)
    source = Path(chat.root, 'raw/input.csv').read_bytes()
    prepared = chat.gateway.prepare_chat_command(chat.payload)
    assert prepared.binding.binding_source == 'worker_bridge'
    instance_id = prepared.binding.specialist_instance_id
    roster = views.project_flow(chat.bound)['team_roster']
    assert roster[0]['specialist_instance_id'] == instance_id
    assert roster[0]['specialist_profile_id'] == 'sp_legacy_242'
    sessions = SessionStore(chat.bound)
    initial = sessions.subscription(prepared.binding.session_id, instance_id)
    history = seed_history(chat)
    other_history = seed_history(chat, 'another-roster')
    other_before = other_history.read_bytes()
    response = chat.api.post('/api/worker/chat/clear', json=chat.payload)
    assert response.status_code == 200, response.json
    assert response.json['data']['specialist_instance_id'] == instance_id
    assert response.json['data']['files_deleted'] == 1
    assert not history.exists() and other_history.read_bytes() == other_before
    after = sessions.subscription(prepared.binding.session_id, instance_id)
    assert after.context_generation != initial.context_generation
    assert sessions.read('chat-results:' + chat.slot, 'cleared_before')
    next_chat = chat.gateway.prepare_chat_command(chat.payload)
    assert next_chat.binding.specialist_instance_id == instance_id
    assert next_chat.binding.session_id == prepared.binding.session_id
    assert len(chat.system.instances.list_instances(project_path=chat.root)) == 1
    assert task_records(chat.bound) == before
    assert Path(chat.root, 'raw/input.csv').read_bytes() == source


def test_failed_roster_write_preserves_history_and_retry_reuses_created_instance(chat, monkeypatch):
    history = seed_history(chat)
    before = history.read_bytes()
    save_team = views.save_team
    def conflict(*a, **kw):
        raise MapCoreConflict('concurrent roster change')
    monkeypatch.setattr(views, 'save_team', conflict)
    response = chat.api.post('/api/worker/chat/clear', json=chat.payload)
    assert response.status_code == 409, response.json
    assert history.read_bytes() == before
    assert not views.project_flow(chat.bound)['team_roster'][0].get('specialist_instance_id')
    instances = chat.system.instances.list_instances(project_path=chat.root)
    assert len(instances) == 1
    assert chat.gateway.store.list_bindings(chat.root) == []  # no legacy fallback
    monkeypatch.setattr(views, 'save_team', save_team)
    prepared = chat.gateway.prepare_chat_command(chat.payload)
    assert prepared.binding.specialist_instance_id == instances[0].instance_id
    assert len(chat.system.instances.list_instances(project_path=chat.root)) == 1
    assert history.read_bytes() == before  # preparing a chat does not clear it


def test_mapcore_missing_instance_never_uses_legacy_fallback(chat, monkeypatch):
    monkeypatch.setattr(chat.gateway.bindings, 'legacy_bridge', lambda **kw: None)
    with pytest.raises(BindingResolutionError, match='no valid instance'):
        chat.gateway.prepare_chat_command(chat.payload)
    assert chat.gateway.store.list_bindings(chat.root) == []


def test_old_empty_gateway_binding_is_repaired_using_existing_instance(chat):
    orphan = chat.system.ensure_instance(project_path=chat.root, profile_id='sp_legacy_242',
                                        roster_entry_id=chat.slot)
    envelope = MessageEnvelope.create(
        source='biolab.worker.chat', message_type='command.specialist_chat.clear',
        project_id=chat.gateway.store.ensure_project_id(chat.root), project_path=chat.root,
        channel_id='biolab.specialist_chat', conversation_id='specialist:' + chat.slot,
        payload=chat.payload,
    )
    old = chat.gateway.bindings._make_decision(envelope, binding_source='legacy_worker',
        decision_reason='Pre-fix compatibility fallback', roster_entry_id=chat.slot,
        worker_id=242, worker_type='python', legacy_compatibility=True)
    assert old.specialist_instance_id is None
    history = seed_history(chat)
    original = history.read_bytes()
    repaired = chat.gateway.prepare_chat_command(chat.payload)
    assert repaired.binding.specialist_instance_id == orphan.instance_id
    assert repaired.binding.session_id == old.session_id
    assert repaired.binding.binding_id == old.binding_id
    assert repaired.binding.resolution_status == 'resolved'
    assert len(chat.system.instances.list_instances(project_path=chat.root)) == 1
    assert views.project_flow(chat.bound)['team_roster'][0]['specialist_instance_id'] == orphan.instance_id
    assert history.read_bytes() == original


@pytest.mark.parametrize('invalid_identity', ['missing', 'different-owner'])
def test_identity_validation_precedes_any_history_deletion(chat, monkeypatch, invalid_identity):
    prepared = chat.gateway.prepare_chat_command(chat.payload)
    sessions = SessionStore(chat.bound)
    sessions.subscription(prepared.binding.session_id, prepared.binding.specialist_instance_id)
    before = sessions.read(prepared.binding.session_id, 'context_generation')
    invalid = replace(prepared, binding=replace(prepared.binding,
        specialist_instance_id=None if invalid_identity == 'missing' else 'spi_other',
        resolution_status='legacy_compatibility' if invalid_identity == 'missing' else 'resolved'))
    monkeypatch.setattr(chat.gateway, 'prepare_chat_command', lambda *a, **kw: invalid)
    history = seed_history(chat)
    original = history.read_bytes()
    response = chat.api.post('/api/worker/chat/clear', json=chat.payload)
    assert response.status_code == 409 and 'No chat history was deleted' in response.json['msg']
    assert history.read_bytes() == original
    assert sessions.read(prepared.binding.session_id, 'context_generation') == before
    assert sessions.read('chat-results:' + chat.slot, 'cleared_before') is None


def test_session_reset_rolls_back_both_fields_on_sql_failure(chat, monkeypatch):
    prepared = chat.gateway.prepare_chat_command(chat.payload)
    sessions = SessionStore(chat.bound)
    sessions.subscription(prepared.binding.session_id, prepared.binding.specialist_instance_id)
    before = sessions.read(prepared.binding.session_id, 'context_generation')
    history = seed_history(chat)
    original = history.read_bytes()
    write = SessionStore._write
    def fail_cutoff(self, conn, scope, key, payload):
        if key == 'cleared_before':
            raise RuntimeError('private SQL diagnostics')
        return write(self, conn, scope, key, payload)
    monkeypatch.setattr(SessionStore, '_write', fail_cutoff)
    response = chat.api.post('/api/worker/chat/clear', json=chat.payload)
    assert response.status_code == 500 and response.is_json
    assert 'reference' in response.json['msg'] and 'private SQL' not in response.text
    assert history.read_bytes() == original
    assert sessions.read(prepared.binding.session_id, 'context_generation') == before
    assert sessions.read('chat-results:' + chat.slot, 'cleared_before') is None


def test_active_reply_cannot_be_cleared(chat, monkeypatch):
    history = seed_history(chat)
    original = history.read_bytes()
    monkeypatch.setattr(routes.specialist_chat_run_service, 'find_active', lambda *a, **kw: {'status': 'running'})
    response = chat.api.post('/api/worker/chat/clear', json=chat.payload)
    assert response.status_code == 409 and 'active Specialist reply' in response.json['msg']
    assert history.read_bytes() == original


def test_file_cleanup_failure_is_not_reported_as_success(chat, monkeypatch):
    history = seed_history(chat)
    original = history.read_bytes()
    remove = routes.os.remove
    def fail_history(path, *a, **kw):
        if Path(path) == history:
            raise PermissionError('history file busy')
        return remove(path, *a, **kw)
    monkeypatch.setattr(routes.os, 'remove', fail_history)
    response = chat.api.post('/api/worker/chat/clear', json=chat.payload)
    assert response.status_code == 500 and response.is_json
    assert response.json['data']['cleanup_errors'] == 1
    assert history.read_bytes() == original


@pytest.mark.parametrize('selection', ['removed-roster', 'wrong-worker'])
def test_bridge_does_not_recreate_removed_or_reassign_other_member(chat, selection):
    before = views.project_flow(chat.bound)
    with pytest.raises(ValueError):
        bridge.ensure_legacy_worker_project_instance(
            project_path=chat.root,
            worker_record=chat.worker if selection == 'removed-roster' else SimpleNamespace(id=999),
            roster_entry_id='removed' if selection == 'removed-roster' else chat.slot,
        )
    assert views.project_flow(chat.bound) == before
    assert chat.system.instances.list_instances(project_path=chat.root) == []


def test_clear_rejects_non_object_payload(chat):
    response = chat.api.post('/api/worker/chat/clear', json=['invalid'])
    assert response.status_code == 400 and response.is_json
