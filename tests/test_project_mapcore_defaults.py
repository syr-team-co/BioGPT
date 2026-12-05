import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from flask import Blueprint, Flask, jsonify

from test_mapcore_store import store
from test_mapcore_migration import seed, write
from backend.services.mapcore import binding, project_bootstrap as bootstrap
from backend.services.mapcore.cutover import activate
from backend.services.mapcore.migration import inventory
from backend.services.mapcore.store import MapCoreNotConfigured, MapCoreConflict
from backend.services.session import specialist_chat_progress_service as progress


@pytest.fixture
def configured(store, monkeypatch):
    monkeypatch.setattr(bootstrap, 'configured_store', lambda: store)
    monkeypatch.setattr(binding, 'configured_store', lambda: store)
    return store


def test_new_project_is_mapcore_idempotent_and_cross_request_safe(configured, tmp_path):
    root = tmp_path / 'new'
    root.mkdir()
    (root / 'input.csv').write_text('x\n1')
    with ThreadPoolExecutor(max_workers=4) as pool:
        rows = list(pool.map(lambda _: bootstrap.ensure_project(root), range(4)))
    pid = rows[0].project_id
    assert {r.project_id for r in rows} == {pid}
    assert configured.project(pid)['authority'] == 'mapcore'
    assert configured.project(pid)['head_seq'] == 1
    assert not (root / '.biolab/plan.json').exists()
    assert json.loads((root / '.biolab/gateway/project_identity.json').read_text())['project_id'] == pid
    assert (root / 'input.csv').read_text() == 'x\n1'


def test_missing_database_never_enables_legacy(tmp_path, monkeypatch):
    def unavailable():
        raise MapCoreNotConfigured('test')
    monkeypatch.setattr(bootstrap, 'configured_store', unavailable)
    with pytest.raises(MapCoreNotConfigured):
        bootstrap.ensure_project(tmp_path)
    assert not binding.is_marked(tmp_path)
    assert not (tmp_path / '.biolab/plan.json').exists()


def test_recover_new_project_after_marker_write_failure(configured, tmp_path, monkeypatch):
    atomic = bootstrap.atomic_json
    monkeypatch.setattr(bootstrap, 'atomic_json', lambda *a: (_ for _ in ()).throw(OSError('crash')))
    with pytest.raises(OSError):
        bootstrap.ensure_project(tmp_path)
    monkeypatch.setattr(bootstrap, 'atomic_json', atomic)
    bound = bootstrap.ensure_project(tmp_path)
    assert configured.project(bound.project_id)['head_seq'] == 1


def test_new_project_plan_edit_is_saved_without_legacy_adoption(configured, tmp_path):
    from test_mapcore_task_commands import create, plan
    from backend.services.session.project_task_tool_service import project_tasks
    from backend.routes.worker_routes import _worker_chat_control_tools
    (tmp_path / 'raw').mkdir()
    (tmp_path / 'raw/input.csv').write_text('sample,value\na,1')
    bound = bootstrap.ensure_project(tmp_path)
    receipt = create(bound.tasks())
    result = project_tasks(str(tmp_path), scope_key='roster:r1', specialist_instance_id='robin',
        chat_run_id='new-chat', operation='plan_change', target_action_id=receipt['action_id'],
        expected_target_version=1, proposal={'change_summary': 'New colours',
                                           'execution_strategy': 'reuse', 'plan': plan(title='New colours')})
    assert result['status'] == 'plan_saved' and result['execution_started'] is False
    assert bound.tasks().current(receipt['action_id'])[0]['plan']['title'] == 'New colours'
    tools = {t['function']['name'] for t in _worker_chat_control_tools(project_path=str(tmp_path))}
    assert 'query_project_map' in tools and 'query_project_tasks' not in tools
    assert not (tmp_path / '.biolab/task_bundles').exists()


def test_mapcore_diagnostic_storage_does_not_replace_recovery_receipts(configured, tmp_path):
    from backend.services.session.chat_tool_diagnostics import save
    from backend.services.session.mapcore_session_store import SessionStore
    bound = bootstrap.ensure_project(tmp_path)
    state = progress.new_state('old request', 'chr_old')
    progress.start_call(str(tmp_path), 'roster:r1', state, 'query_project_map', {'view': 'tasks'})
    progress.finish_call(str(tmp_path), 'roster:r1', state, {'ok': True})
    diagnostic = {'chat_run_id': 'chr_failure', 'code': 'invalid_tool_protocol'}
    save(str(tmp_path), 'roster:r1', diagnostic)
    assert SessionStore(bound).read('roster:r1', 'latest_diagnostic') == diagnostic
    assert progress.load(str(tmp_path), 'roster:r1')['progress_id'] == state['progress_id']


def test_legacy_entry_fails_closed_until_verified_cutover(configured, tmp_path):
    seed(tmp_path)
    before = (tmp_path / '.biolab/plan.json')
    with pytest.raises(bootstrap.LegacyMigrationRequired):
        bootstrap.ensure_project(tmp_path)
    assert not before.exists() and not binding.is_marked(tmp_path)


def test_all_chat_and_action_entry_points_share_new_default(configured, tmp_path):
    app = Flask(__name__)
    worker = Blueprint('worker', __name__)
    worker.add_url_rule('/api/worker/chat/send', 'send', lambda: jsonify(ok=True), methods=['POST'])
    worker.add_url_rule('/api/worker/execution-session/actions', 'actions', lambda: jsonify(ok=True), methods=['POST'])
    app.register_blueprint(worker)
    bootstrap.install(app)
    for index, endpoint in enumerate(('/api/worker/chat/send', '/api/worker/execution-session/actions')):
        root = tmp_path / str(index)
        root.mkdir()
        response = app.test_client().post(endpoint, json={'current_folder': str(root)})
        assert response.status_code == 200
        assert binding.resolve(root)
    legacy = tmp_path / 'old'
    seed(legacy)
    response = app.test_client().post('/api/worker/chat/send', json={'current_folder': str(legacy)})
    assert response.status_code == 409
    assert response.json['error_code'] == 'mapcore_migration_required'


@pytest.mark.parametrize('payload', [[], [1], 'not an object', 42, True])
def test_authority_guard_rejects_non_object_json_before_dispatch(monkeypatch, payload):
    app = Flask(__name__)
    worker = Blueprint('worker', __name__)
    def forbidden(*a, **kw):
        pytest.fail('Invalid JSON must not dispatch a command or initialize a project')
    worker.add_url_rule('/api/worker/chat/clear', 'clear', forbidden, methods=['POST'])
    app.register_blueprint(worker)
    monkeypatch.setattr(bootstrap, 'ensure_project', forbidden)
    bootstrap.install(app)
    response = app.test_client().post('/api/worker/chat/clear', json=payload)
    assert response.status_code == 400 and response.is_json
    assert response.json['msg'] == 'A JSON object is required'


def test_workspace_load_uses_mapcore_without_legacy_repairs(configured, tmp_path, monkeypatch):
    from backend.routes import workspace_routes as routes
    def forbidden(*a, **kw):
        pytest.fail('Loading MapCore must not repair or read stale legacy state')
    for name in ('ensure_plan_worker_assignments', 'load_goal_profile', 'load_profile_text'):
        monkeypatch.setattr(routes, name, forbidden)
    app = Flask(__name__)
    app.register_blueprint(routes.workspace_bp)
    bootstrap.install(app)
    response = app.test_client().get('/api/workspace/load', query_string={'folder': str(tmp_path)})
    assert response.status_code == 200 and response.json['data']['authority'] == 'mapcore'
    before = configured.project(binding.resolve(tmp_path).project_id)['head_seq']
    assert app.test_client().get('/api/workspace/load', query_string={'folder': str(tmp_path)}).status_code == 200
    assert configured.project(binding.resolve(tmp_path).project_id)['head_seq'] == before


def test_cutover_preserves_results_run_trace_and_chat_recovery(configured, tmp_path):
    seed(tmp_path)
    source = tmp_path / '.biolab/sessions/execution/exec1/session.json'
    session = json.loads(source.read_text())
    for action in [*session['actions'], session['current_action']]:
        action.update(task_root_dir='outputs/T011', output_dir='outputs/T011')
    write(tmp_path, 'sessions/execution/exec1/session.json', session)
    output = tmp_path / 'outputs/T011/report.md'
    output.parent.mkdir(parents=True)
    output.write_text('real result')
    write(tmp_path, 'task_bundles/a1/runs/run1.json', {
        'action_id': 'a1', 'execution_run_id': 'run1', 'status': 'completed',
        'output_files': ['outputs/T011/report.md'], 'tool_calls': [{'tool': 'read_file', 'result': 'real'}]})
    write(tmp_path, 'session_engine/chat_runs/chr_test.json', {
        'run_id': 'chr_test', 'status': 'completed', 'worker_id': 7, 'roster_entry_id': 'r1'})
    state = progress.new_state('read', 'chr_test')
    progress.start_call(str(tmp_path), 'roster:r1', state, 'project_files', {'operation': 'read', 'path': 'report.md'})
    progress.finish_call(str(tmp_path), 'roster:r1', state, {'ok': True, 'content': 'previous result'})
    snapshot = inventory(str(tmp_path))
    before = {p: (tmp_path / p).read_bytes() for p in snapshot['source_files']}
    result = activate(configured, str(tmp_path), offline_confirmed=True)
    bound = bootstrap.ensure_project(tmp_path)
    assert result['file_verification']['unavailable'] == 0
    assert bound.tasks().current('a1')[1]['status'] == 'completed'
    assert bound.executions().trace('a1', 'run1')['calls'][0]['result'] == 'real'
    assert progress.load(str(tmp_path), 'roster:r1')['receipts'][0]['result']['content'] == 'previous result'
    assert all((tmp_path / p).read_bytes() == raw for p, raw in before.items())
    assert output.read_text() == 'real result'


def test_active_chat_and_missing_outputs_block_migration(configured, tmp_path):
    seed(tmp_path)
    path = write(tmp_path, 'session_engine/chat_runs/chr_test.json', {'run_id': 'chr_test', 'status': 'running'})
    with pytest.raises(MapCoreConflict, match='active Chat Run'):
        activate(configured, str(tmp_path), offline_confirmed=True)
    write(tmp_path, str(path.relative_to(tmp_path / '.biolab')), {'run_id': 'chr_test', 'status': 'completed'})
    for _ in range(2):
        with pytest.raises(MapCoreConflict, match='recorded outputs'):
            activate(configured, str(tmp_path), offline_confirmed=True)
    assert configured.project('legacy')['authority'] == 'staged'
