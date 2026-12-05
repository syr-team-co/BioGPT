"""Team imports use the real MapCore store, without editing task ownership."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask
from sqlalchemy import select
from test_mapcore_planning_adapters import live, store
from test_mapcore_task_commands import create

from backend.routes import worker_routes
from backend.services.biolab import project_flow_service
from backend.services.mapcore import schema as db
from backend.services.mapcore.binding import MapCoreAuthorityError, resolve
from backend.services.mapcore.store import MapCoreConflict
from backend.services.mapcore.views import project_flow


def client(monkeypatch):
    app = Flask(__name__)
    app.config['TESTING'] = True
    app.register_blueprint(worker_routes.worker_bp)
    monkeypatch.setattr(worker_routes, 'get_worker_record', lambda wid: SimpleNamespace(
        id=wid, worker_name='CliExpert', worker_type='python', persona_prompt='Clinical analyst',
    ) if wid == 242 else None)
    monkeypatch.setattr(project_flow_service, 'publish_plan_update', lambda *a: None)
    return app.test_client()


def request(root, **selection):
    return {'current_folder': root, 'run_id': 123, 'selections': [{
        'worker_id': 242, 'worker_type': 'python', 'roster_only': True, **selection,
    }]}


def task_records(bound):
    with bound.store.engine.connect() as conn:
        return [dict(r) for r in conn.execute(select(db.entities).where(
            db.entities.c.project_id == bound.project_id,
            db.entities.c.entity_type != 'workspace_view',
        ).order_by(db.entities.c.entity_type, db.entities.c.entity_id)).mappings()]


@pytest.mark.parametrize('existing_task', [False, True])
@pytest.mark.parametrize('roster_only', [False, True])
def test_import_commits_once_without_legacy_writes_or_task_reassignment(
    live, monkeypatch, existing_task, roster_only,
):
    root, commands = live
    if existing_task:
        create(commands)
    bound = resolve(root)
    records_before = task_records(bound)
    files_before = {str(p): p.read_bytes() for p in Path(root).rglob('*') if p.is_file()}
    head = bound.store.project(bound.project_id)['head_seq']
    api = client(monkeypatch)

    def forbidden(*a, **kw):
        raise AssertionError('MapCore import entered legacy writes/normalization/run sync')

    for name in ('save_plan_json', 'ensure_plan_worker_assignments',
                 '_load_active_run_bundle', 'sync_run_plan_bundle'):
        monkeypatch.setattr(worker_routes, name, forbidden)

    response = api.post('/api/worker/bind_team', json=request(root, roster_only=roster_only))
    assert response.status_code == 200, response.json
    data = response.json['data']
    assert data['applied'] == 1
    assert data['run_updated'] is False and data['run_id'] is None
    assert data['team_roster'] == project_flow(bound)['team_roster']
    assert [r['worker_id'] for r in data['team_roster']] == [242]
    assert bound.store.project(bound.project_id)['head_seq'] == head + 1
    assert task_records(bound) == records_before
    assert {str(p): p.read_bytes() for p in Path(root).rglob('*') if p.is_file()} == files_before

    # A retry must not duplicate membership or emit another map change.
    retry = api.post('/api/worker/bind_team', json=request(root, roster_only=roster_only))
    assert retry.status_code == 200 and retry.json['data']['applied'] == 0
    assert retry.json['data']['team_roster'] == data['team_roster']
    assert bound.store.project(bound.project_id)['head_seq'] == head + 1


def test_removed_member_can_be_added_again_without_restoring_legacy_task_bindings(live, monkeypatch):
    root, commands = live
    create(commands)
    bound = resolve(root)
    records_before = task_records(bound)
    api = client(monkeypatch)
    monkeypatch.setattr(worker_routes, '_load_active_run_bundle', lambda *a, **kw: (0, None))
    monkeypatch.setattr(worker_routes.worker_gateway.store, 'list_bindings', lambda *a: [])
    added = api.post('/api/worker/bind_team', json=request(root))
    assert added.status_code == 200, added.json
    entry = added.json['data']['team_roster'][0]
    removed = api.post('/api/worker/remove_from_team', json={
        'current_folder': root, 'roster_entry_id': entry['roster_entry_id'], 'worker_id': 242,
    })
    assert removed.status_code == 200, removed.json
    assert project_flow(bound)['team_roster'] == []
    again = api.post('/api/worker/bind_team', json=request(root))
    assert again.status_code == 200, again.json
    assert [r['worker_id'] for r in again.json['data']['team_roster']] == [242]
    assert task_records(bound) == records_before


def test_missing_profile_does_not_write_project(live, monkeypatch):
    root, _ = live
    bound = resolve(root)
    api = client(monkeypatch)
    head = bound.store.project(bound.project_id)['head_seq']
    response = api.post('/api/worker/bind_team', json=request(root, worker_id=999))
    assert response.status_code == 404 and response.is_json
    assert bound.store.project(bound.project_id)['head_seq'] == head


def test_stale_team_write_is_json_conflict_and_leaves_map_unchanged(live, monkeypatch):
    from backend.services.mapcore import views
    root, _ = live
    bound = resolve(root)
    api = client(monkeypatch)
    save_team = views.save_team
    def stale_save(binding, plan):
        save_team(binding, {**plan, 'layout_revision': 999})
    monkeypatch.setattr(views, 'save_team', stale_save)
    head = bound.store.project(bound.project_id)['head_seq']
    response = api.post('/api/worker/bind_team', json=request(root))
    assert response.status_code == 409 and response.is_json
    assert project_flow(bound)['team_roster'] == []
    assert bound.store.project(bound.project_id)['head_seq'] == head


def test_broken_mapcore_binding_never_falls_back_to_legacy(live, monkeypatch):
    from backend.services.mapcore import binding
    root, _ = live
    api = client(monkeypatch)
    def unavailable():
        raise MapCoreAuthorityError('database unavailable')
    monkeypatch.setattr(binding, 'configured_store', unavailable)
    response = api.post('/api/worker/bind_team', json=request(root))
    assert response.status_code == 503 and response.is_json
    assert 'MapCore' in response.json['msg']


@pytest.mark.parametrize(('failure', 'status', 'message'), [
    (MapCoreConflict('stale revision'), 409, 'Refresh'),
    (MapCoreAuthorityError('private SQL internals'), 503, 'MapCore'),
    (RuntimeError('private SQL internals'), 500, 'reference'),
])
def test_team_errors_are_json_and_do_not_expose_internals(monkeypatch, failure, status, message):
    api = client(monkeypatch)
    def fail(_payload):
        raise failure
    monkeypatch.setattr(worker_routes, '_bind_worker_team', fail)
    response = api.post('/api/worker/bind_team', json=request('/unused'))
    assert response.status_code == status and response.is_json
    assert response.json['code'] == status and message in response.json['msg']
    assert 'private SQL internals' not in response.text


def test_team_rejects_non_object_payload(monkeypatch):
    response = client(monkeypatch).post('/api/worker/bind_team', json=['invalid'])
    assert response.status_code == 400 and response.is_json
