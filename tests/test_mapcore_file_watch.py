import time
from pathlib import Path
from io import BytesIO
import pytest
from flask import Flask
from sqlalchemy import select, update
from test_mapcore_planning_adapters import live, store
from backend.services.mapcore import binding, schema as db
from backend.services.files import mapcore_watch as watch


def ready(bound):
    with bound.store.engine.begin() as conn:
        rows = conn.execute(select(db.session_state).where(db.session_state.c.project_id == bound.project_id,
                                db.session_state.c.scope == watch.SCOPE)).mappings().all()
        for row in rows:
            conn.execute(update(db.session_state).where(db.session_state.c.project_id == bound.project_id,
                         db.session_state.c.scope == watch.SCOPE, db.session_state.c.key == row['key'])
                         .values(payload={**row['payload'], 'after': 0}))
    watch.drain(bound)


def test_studio_edits_do_not_advance_workspace_map_or_cursor(live):
    from backend.services.files.mapcore_content import observe
    root, _ = live
    bound = binding.resolve(root)
    observe(bound.files(), baseline=True)
    before = bound.store.project(bound.project_id)['head_seq']
    folder = Path(root) / 'studio/S001/outputs'
    folder.mkdir(parents=True)
    (folder / 'figure.pdf').write_bytes(b'%PDF studio')
    watch.enqueue(bound, ['studio/S001/outputs/figure.pdf'])
    ready(bound)
    observe(bound.files())  # startup/overflow recovery must exclude Studio too
    observe(bound.files(), ['studio/S001/outputs/figure.pdf'])
    assert bound.store.project(bound.project_id)['head_seq'] == before


def test_native_notification_durable_deduplicated_and_idle_does_not_scan(live, monkeypatch):
    root, commands = live
    bound = binding.resolve(root)
    watcher = watch.NativeWatch(bound)
    try:
        (Path(root) / 'external.txt').write_text('outside')
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with bound.store.read_snapshot() as conn:
                count = len(conn.execute(select(db.session_state).where(db.session_state.c.scope == watch.SCOPE)).all())
            if count:
                break
            time.sleep(.1)
        assert count
        ready(bound)
        changes = bound.store.project(bound.project_id)['head_seq']
        watch.enqueue(bound, ['external.txt'], origin='windows_host')
        ready(bound)
        assert bound.store.project(bound.project_id)['head_seq'] == changes
        monkeypatch.setattr(watch, 'observe', lambda *a, **k: pytest.fail('Idle inbox must not scan files'))
        watch.drain(bound)
    finally:
        watcher.close()


def http(live, monkeypatch):
    from backend.routes import file_routes as routes
    root, commands = live
    monkeypatch.setattr(routes, 'FILES_DIR', str(Path(root).parent))
    monkeypatch.setattr(routes, 'BASE_DIR', str(Path(root).parent))
    app = Flask(__name__)
    app.register_blueprint(routes.files_bp)
    return app.test_client()


def test_file_manager_save_rename_trash_and_mkdir_use_file_service(live, monkeypatch):
    root, commands = live
    client = http(live, monkeypatch)
    result = client.post('/api/files/newFolder', json={'path': root, 'newDirName': 'inputs'})
    assert result.status_code == 200, result.json
    for content in [b'before', b'after']:
        result = client.post('/api/files/upload', data={'path': root + '/inputs', 'file': (BytesIO(content), 'test.txt')})
        assert result.status_code == 200, result.json
        assert result.json['data']['file_operation']['status'] == 'completed'
    result = client.post('/api/files/rename', json={'path': root + '/inputs/test.txt', 'name': 'new.txt'})
    assert result.status_code == 200, result.json
    assert (Path(root) / 'inputs/new.txt').read_bytes() == b'after'
    result = client.post('/api/files/delete', json={'path': root + '/inputs/new.txt'})
    assert result.status_code == 200, result.json
    assert result.json['data']['recoverable']
    assert not (Path(root) / 'inputs/new.txt').exists()


def test_host_notifications_auth_and_scope(live, monkeypatch):
    from backend.services.mapcore import store as module
    root, commands = live
    client = http(live, monkeypatch)
    token = Path(root).parent / 'instance/file-watch-token'
    token.parent.mkdir()
    token.write_text('test-secret')
    monkeypatch.setattr(module, 'configured_store', lambda: commands.store)
    assert client.post('/api/files/watch-events', json={'paths': None}).status_code == 403
    headers = {'X-File-Watch-Token': 'test-secret'}
    assert client.post('/api/files/watch-events', headers=headers, json={'paths': ['../outside']}).status_code == 409
    assert client.post('/api/files/watch-events', headers=headers, json={'paths': ['project/inputs/test.txt']}).status_code == 200
    with commands.store.read_snapshot() as conn:
        rows = list(conn.execute(select(db.session_state).where(db.session_state.c.scope == watch.SCOPE)).mappings())
    assert len(rows) == 1 and rows[0]['payload']['paths'] == ['inputs/test.txt']
