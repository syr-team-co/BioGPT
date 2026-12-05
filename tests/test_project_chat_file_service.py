import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.files import project_chat_file_service as files
from backend.services.files import task_bundle_service as bundles

pytestmark = pytest.mark.usefixtures('approve_chat_plan_review')


@pytest.fixture(autouse=True)
def no_global_audit(monkeypatch):
    monkeypatch.setattr(files, '_audit', lambda *a, **k: None)


def tool(project, **args):
    return files.project_files(str(project), scope_key='worker:239', specialist_instance_id='spi_robin', **args)


def test_inspect_and_combine_existing_reports_without_action(tmp_path):
    for name in ('T012', 'T013'):
        root = tmp_path / 'outputs' / name
        root.mkdir(parents=True)
        (root / 'report.md').write_text(f'Real results from {name}', encoding='utf-8')
        (root / 'task_card.json').write_text('{"action_id":"old"}')
    listing = tool(tmp_path, operation='list', path='outputs')
    assert len(listing['entries']) == 2
    one = tool(tmp_path, operation='read', path='/workspace/project_data/outputs/T012/report.md')
    two = tool(tmp_path, operation='read', path='outputs/T013/report.md')
    tool(tmp_path, operation='mkdir', path='outputs/quick_combined')
    copied = tool(tmp_path, operation='copy', path='outputs/T013', destination='outputs/quick_combined/T013')
    assert copied['ok'] and not (tmp_path / 'outputs/quick_combined/T013/task_card.json').exists()
    saved = tool(tmp_path, operation='write', path='outputs/quick_combined/summary.md', content=one['content'] + '\n' + two['content'])
    assert saved['ok']
    assert 'Real results' in tool(tmp_path, operation='read', path=saved['path'])['content']
    assert not list(tmp_path.glob('.biolab/sessions/execution/*/session.json'))
    assert (tmp_path / 'outputs/T012/report.md').read_text() == one['content']


@pytest.mark.parametrize('operation', ['write', 'copy', 'move', 'trash'])
def test_destructive_ops_require_exact_ui_approval_and_preserve_backup(tmp_path, operation):
    (tmp_path / 'a.txt').write_text('original')
    (tmp_path / 'source.txt').write_text('new copy')
    args = {'operation': operation, 'path': 'a.txt'}
    if operation == 'write':
        args['content'] = 'new content'
    if operation == 'copy':
        args.update(path='source.txt', destination='a.txt')
    if operation == 'move':
        args['destination'] = 'moved.txt'
    proposed = tool(tmp_path, **args)
    assert proposed['status'] == 'pending' and not proposed['ok']
    assert (tmp_path / 'a.txt').read_text() == 'original'
    with pytest.raises(ValueError, match='Specialist'):
        files.decide(str(tmp_path), 'worker:241', proposed['operation_id'], approve=True)
    outcome = files.decide(str(tmp_path), 'worker:239', proposed['operation_id'], approve=True)
    assert outcome['ok'] and outcome['status'] == 'succeeded'
    assert files.decide(str(tmp_path), 'worker:239', proposed['operation_id'], approve=True) == {k: v for k, v in outcome.items() if k != 'project_file_result'}
    if operation != 'move':
        assert bundles.safe_path(str(tmp_path), outcome['backup_path'], internal=True).read_text() == 'original'
    if operation == 'trash':
        assert not (tmp_path / 'a.txt').exists()
        files.restore(str(tmp_path), 'worker:239', proposed['operation_id'])
        assert (tmp_path / 'a.txt').read_text() == 'original'


def test_cancel_stale_and_expired_approval_never_mutate(tmp_path):
    (tmp_path / 'a').write_text('one')
    cancel = tool(tmp_path, operation='trash', path='a')
    assert files.decide(str(tmp_path), 'worker:239', cancel['operation_id'], approve=False)['status'] == 'cancelled'
    files.decide(str(tmp_path), 'worker:239', cancel['operation_id'], approve=True)
    assert (tmp_path / 'a').read_text() == 'one'
    stale = tool(tmp_path, operation='write', path='a', content='new')
    (tmp_path / 'a').write_text('changed since preview')
    assert files.decide(str(tmp_path), 'worker:239', stale['operation_id'], approve=True)['status'] == 'stale'
    assert (tmp_path / 'a').read_text() == 'changed since preview'
    expired = tool(tmp_path, operation='trash', path='a')
    row = files.operation_receipt(str(tmp_path), 'worker:239', expired['operation_id'])
    row['expires_at'] = 0
    files._save(str(tmp_path), row)
    assert files.decide(str(tmp_path), 'worker:239', expired['operation_id'], approve=True)['status'] == 'stale'


@pytest.mark.parametrize('path', ['../outside', '/etc/passwd', '.biolab/secret', 'outputs/../raw', 'C:/secret'])
def test_paths_cannot_escape_or_access_control_state(tmp_path, path):
    with pytest.raises(ValueError):
        tool(tmp_path, operation='read', path=path)


def test_symlink_and_task_metadata_not_mutable(tmp_path):
    (tmp_path / 'original').write_text('data')
    (tmp_path / 'link').symlink_to(tmp_path / 'original')
    with pytest.raises(ValueError):
        tool(tmp_path, operation='trash', path='link')
    with pytest.raises(ValueError, match='control'):
        tool(tmp_path, operation='write', path='task_card.json', content='{"status":"completed"}')


def test_page_utf8_without_losing_characters(tmp_path):
    content = '刘sir，已有结果\n' * 2000
    (tmp_path / 'report.md').write_text(content, encoding='utf-8')
    chunks, offset = [], 0
    while True:
        result = tool(tmp_path, operation='read', path='report.md', offset=offset)
        assert len(json.dumps(result, ensure_ascii=False)) < 8000
        chunks.append(result['content'])
        if 'next_offset' not in result:
            break
        offset = result['next_offset']
    assert ''.join(chunks) == content


def test_active_and_verified_task_results_cannot_be_changed_by_quick_files(tmp_path):
    task = tmp_path / 'outputs/T013'
    task.mkdir(parents=True)
    (task / 'report.md').write_text('verified original')
    bundles.write_json(bundles._state_path(str(tmp_path), 'act_13'), {
        'action_id': 'act_13', 'root_dir': 'outputs/T013', 'latest_status': 'running'})
    with pytest.raises(ValueError, match='active'):
        tool(tmp_path, operation='move', path='outputs/T013', destination='outputs/moved')
    (tmp_path / 'loose.txt').write_text('not allowed here')
    with pytest.raises(ValueError, match='active'):
        tool(tmp_path, operation='move', path='loose.txt', destination='outputs/T013/loose.txt')
    bundles.write_json(bundles._state_path(str(tmp_path), 'act_13'), {
        'action_id': 'act_13', 'root_dir': 'outputs/T013', 'latest_status': 'completed'})
    with pytest.raises(ValueError, match='preserved'):
        tool(tmp_path, operation='write', path='outputs/T013/report.md', content='altered')
    assert tool(tmp_path, operation='copy', path='outputs/T013/report.md', destination='outputs/quick/report.md')['ok']


@pytest.mark.parametrize('provider', ['openai', 'openai_codex_oauth'])
def test_chat_read_write_loop_never_proposes_action(tmp_path, provider, monkeypatch):
    from backend.routes import worker_routes as routes
    (tmp_path / 'report.md').write_text('T013 contains real results')
    calls = []

    class Completions:
        def create(self, **kwargs):
            calls.append(kwargs)
            if len(calls) < 3:
                args = {'operation': 'read', 'path': 'report.md'} if len(calls) == 1 else {'operation': 'write', 'path': 'outputs/quick_summary.md', 'content': 'Based on report.md: real results'}
                if len(calls) == 2:
                    assert any('T013 contains real results' in str(m.get('content')) for m in kwargs['messages'])
                msg = SimpleNamespace(content=json.dumps({'tool': 'project_files', 'args': args}), tool_calls=None) if provider == 'openai_codex_oauth' else SimpleNamespace(content='', tool_calls=[
                    SimpleNamespace(id=f'call_{len(calls)}', type='function', function=SimpleNamespace(name='project_files', arguments=json.dumps(args)))])
            else:
                msg = SimpleNamespace(content=json.dumps({'final': '已整理已有结果'}) if provider == 'openai_codex_oauth' else '已整理已有结果', tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    monkeypatch.setattr(routes, '_prepare_worker_execution_action', lambda **k: pytest.fail('No task card needed'))
    reply = routes._run_worker_chat_completion(client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())),
        model_name='test', messages=[{'role': 'user', 'content': '不用任务卡，读报告写个简短汇总'}],
        current_folder=str(tmp_path), worker_id=239, worker_type='Test', worker_name='Robin', specialist_instance_id='spi_robin', provider_type=provider)
    assert '已整理' in reply and (tmp_path / 'outputs/quick_summary.md').exists()


def test_ui_approval_endpoint_is_separate_from_model_tools(tmp_path, monkeypatch):
    from flask import Flask
    from backend.routes import project_chat_file_routes as routes
    from backend.routes.worker_routes import _worker_chat_control_tools
    (tmp_path / 'file.txt').write_text('keep until approval')
    row = tool(tmp_path, operation='trash', path='file.txt')
    app = Flask(__name__)
    app.register_blueprint(routes.project_chat_files_bp)
    monkeypatch.setattr(routes, '_scope', lambda: (str(tmp_path), 'worker:239', {'decision': 'approve'}))
    assert 'approve_file_operation' not in [t['function']['name'] for t in _worker_chat_control_tools()]
    response = app.test_client().post(f"/api/worker/chat/file-operations/{row['operation_id']}/decision")
    assert response.status_code == 200 and response.json['data']['ok']
    assert not (tmp_path / 'file.txt').exists()


def test_tree_delete_endpoint_protects_raw_inputs_and_only_proposes_results(tmp_path, monkeypatch):
    from flask import Flask, request
    from backend.routes import project_chat_file_routes as routes
    (tmp_path / 'raw.txt').write_text('irreplaceable input')
    (tmp_path / 'outputs').mkdir()
    (tmp_path / 'outputs/report.md').write_text('generated result')
    app = Flask(__name__)
    app.register_blueprint(routes.project_chat_files_bp)
    monkeypatch.setattr(routes, '_scope', lambda: (str(tmp_path), 'project', request.get_json()))
    client = app.test_client()
    raw = client.post('/api/worker/chat/file-operations', json={'entrypoint': 'project_tree', 'operation': 'trash', 'path': 'raw.txt'})
    assert raw.status_code == 409 and 'Raw inputs are protected' in raw.json['msg']
    result = client.post('/api/worker/chat/file-operations', json={'entrypoint': 'project_tree', 'operation': 'trash', 'path': 'outputs/report.md'})
    assert result.status_code == 200 and result.json['data']['status'] == 'pending'
    assert (tmp_path / 'raw.txt').read_text() == 'irreplaceable input'
    assert (tmp_path / 'outputs/report.md').read_text() == 'generated result'


def test_file_confirmation_wording_does_not_trigger_task_card_repair(tmp_path):
    from backend.routes.worker_routes import _prepare_worker_execution_action
    structured = {'content': '文件操作已准备好，等待确认；不用任务卡。', 'execution_action_status': 'missing'}
    result = _prepare_worker_execution_action(folder=str(tmp_path), worker_id=239, worker_type='Test',
        worker_name='Robin', roster_entry_id='', specialist_instance_id='spi_robin', specialist_profile_id='sp_robin',
        persona_prompt='', structured_reply=structured, gateway_command=None)
    assert result is None and 'execution_action_error' not in structured


def test_operation_records_are_audited_without_storing_full_text_in_observer(tmp_path, monkeypatch):
    events = []
    monkeypatch.setattr(files, '_audit', lambda project, row, status: events.append((dict(row), status)))
    result = tool(tmp_path, operation='write', path='summary.md', content='verified summary', chat_run_id='chr_1')
    assert result['status'] == 'succeeded'
    assert [status for row, status in events] == ['executing', 'succeeded']
    assert events[-1][0]['path'] == 'summary.md' and events[-1][0]['chat_run_id'] == 'chr_1'
    assert events[-1][0]['content_hash']
    receipt = tool(tmp_path, operation='receipt', operation_id=result['operation_id'])
    assert receipt['status'] == 'succeeded'


def test_changed_pending_content_cannot_replace_approved_bytes(tmp_path):
    (tmp_path / 'a').write_text('original')
    result = tool(tmp_path, operation='write', path='a', content='approved preview')
    content_path = files._store(str(tmp_path)) / result['operation_id'] / 'content.txt'
    content_path.write_text('not the preview')
    outcome = files.decide(str(tmp_path), 'worker:239', result['operation_id'], approve=True)
    assert outcome['status'] == 'failed'
    assert (tmp_path / 'a').read_text() == 'original'
