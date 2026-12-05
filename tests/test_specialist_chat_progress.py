import json

import pytest

from backend.services.session import specialist_chat_progress_service as progress

pytestmark = pytest.mark.usefixtures('approve_chat_plan_review')


def call(name, args):
    return {'id': 'call_1', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}


def run(routes, tmp_path, **kwargs):
    return routes._run_worker_chat_completion(client=object(), model_name='test',
        messages=[{'role': 'system', 'content': 'Test'}, {'role': 'user', 'content': '继续'}],
        current_folder=str(tmp_path), worker_id=239, worker_name='Robin', worker_type='test',
        user_message='整理已存在的报告', **kwargs)


@pytest.mark.parametrize('provider', ['', 'openai_codex_oauth'])
def test_budget_reserves_tool_free_summary_and_saved_outputs(tmp_path, monkeypatch, provider):
    from backend.routes import worker_routes as routes
    monkeypatch.setattr(routes, 'WORKER_CHAT_TOOL_MAX_ROUNDS', 1)
    requests = []
    def stream(**kwargs):
        requests.append(kwargs['kwargs'])
        if len(requests) == 1:
            args = {'operation': 'write', 'path': 'outputs/summary.md', 'content': 'summary'}
            return (json.dumps({'tool': 'project_files', 'args': args}), []) if provider else ('', [call('project_files', args)])
        assert 'tools' not in kwargs['kwargs']
        assert 'outputs/summary.md' in kwargs['kwargs']['messages'][-1]['content']
        text = '摘要已生成：outputs/summary.md；完整核查尚未完成，可以继续。'
        return (json.dumps({'final': text}) if provider else text), []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr('backend.services.files.project_chat_file_service._audit', lambda *a: None)
    reply = run(routes, tmp_path, provider_type=provider)
    assert 'summary.md' in reply and len(requests) == 2
    assert (tmp_path / 'outputs/summary.md').read_text() == 'summary'
    state = progress.load(str(tmp_path), 'worker:239')
    assert state['status'] == 'paused'
    assert state['receipts'][0]['result']['status'] == 'succeeded'
    assert 'content' not in state['receipts'][0]['args']


def test_reserved_summary_cannot_execute_more_tools_and_fallback_lists_real_file(tmp_path, monkeypatch):
    from backend.routes import worker_routes as routes
    monkeypatch.setattr(routes, 'WORKER_CHAT_TOOL_MAX_ROUNDS', 1)
    calls = []
    def stream(**kwargs):
        calls.append(1)
        if len(calls) == 1:
            return '', [call('project_files', {'operation': 'write', 'path': 'summary.md', 'content': 'done'})]
        return '', [call('project_files', {'operation': 'trash', 'path': 'summary.md'})]
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr('backend.services.files.project_chat_file_service._audit', lambda *a: None)
    reply = run(routes, tmp_path)
    assert 'summary.md' in reply and 'not confirmed' in reply
    assert (tmp_path / 'summary.md').exists()
    assert len(progress.load(str(tmp_path), 'worker:239')['receipts']) == 1


def test_continue_recovers_exact_read_content_and_next_offset_after_restart(tmp_path, monkeypatch):
    from backend.routes import worker_routes as routes
    state = progress.new_state('整理报告', 'chr_previous')
    progress.start_call(str(tmp_path), 'worker:239', state, 'project_files', {'operation': 'read', 'path': 'report.md', 'offset': 2800})
    progress.finish_call(str(tmp_path), 'worker:239', state, {'ok': True, 'status': 'succeeded', 'content': 'previous verified text', 'next_offset': 5600})
    progress.finish(str(tmp_path), 'worker:239', state, 'paused', '读取未完成')
    seen = []
    def stream(**kwargs):
        messages = kwargs['kwargs']['messages']
        seen.append(messages)
        if len(seen) == 1:
            assert any(state['progress_id'] in str(m.get('content')) for m in messages)
            return '', [call('read_chat_progress', {'index': 0})]
        receipt = json.loads(messages[-1]['content'])
        assert receipt['receipt']['result']['content'] == 'previous verified text'
        assert receipt['receipt']['result']['next_offset'] == 5600
        return '已接上之前读取进度。', []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    reply = run(routes, tmp_path)
    assert '已接上' in reply
    assert progress.load(str(tmp_path), 'worker:241', state['progress_id']) == {}
    assert progress.load(str(tmp_path), 'roster:other', state['progress_id']) == {}


def test_rejected_identical_call_is_not_reexecuted(tmp_path, monkeypatch):
    from backend.routes import worker_routes as routes
    executed = []
    seen = []
    def stream(**kwargs):
        seen.append(1)
        if len(seen) <= 2:
            return '', [call('quick_exec', {'language': 'python', 'code': "open('/outside')"})]
        result = json.loads(kwargs['kwargs']['messages'][-1]['content'])
        assert result['repeated_call_skipped']
        return '路径被拒绝，未重复执行。', []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: executed.append(kw) or {'ok': False, 'status': 'rejected', 'reason': 'path outside'})
    assert '未重复' in run(routes, tmp_path)
    assert len(executed) == 1


def test_final_model_failure_keeps_receipts_and_factual_handoff(tmp_path, monkeypatch):
    from backend.routes import worker_routes as routes
    monkeypatch.setattr(routes, 'WORKER_CHAT_TOOL_MAX_ROUNDS', 1)
    def stream(**kwargs):
        if kwargs['kwargs'].get('tools'):
            return '', [call('project_files', {'operation': 'write', 'path': 'summary.md', 'content': 'done'})]
        raise RuntimeError('provider unavailable')
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr('backend.services.files.project_chat_file_service._audit', lambda *a: None)
    assert 'summary.md' in run(routes, tmp_path)
    assert progress.load(str(tmp_path), 'worker:239')['status'] == 'paused'


def test_unknown_effects_and_greeting_do_not_erase_progress(tmp_path, monkeypatch):
    from backend.routes import worker_routes as routes
    state = progress.new_state('write', 'chr_old')
    progress.start_call(str(tmp_path), 'worker:239', state, 'project_files', {'operation': 'write', 'path': 'summary.md'})
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', lambda **kw: ('你好', []))
    run(routes, tmp_path)
    loaded = progress.load(str(tmp_path), 'worker:239')
    assert loaded['progress_id'] == state['progress_id']
    assert loaded['receipts'][0]['status'] == 'started'
    assert 'unknown effects' in progress.context(str(tmp_path), 'worker:239')


def test_preupgrade_file_receipts_are_recoverable_without_rewriting_outputs(tmp_path, monkeypatch):
    from backend.services.files import project_chat_file_service as files
    monkeypatch.setattr(files, '_audit', lambda *a: None)
    result = files.project_files(str(tmp_path), scope_key='worker:239', specialist_instance_id='spi_robin',
        operation='write', path='old_summary.md', content='existing')
    context = progress.context(str(tmp_path), 'worker:239')
    assert 'old_summary.md' in context and result['operation_id'] in context
    assert progress.context(str(tmp_path), 'worker:241') == ''
    assert progress.load(str(tmp_path), 'worker:239') == {}
    assert (tmp_path / 'old_summary.md').read_text() == 'existing'
