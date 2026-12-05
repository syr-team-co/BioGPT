import json

import pytest
from test_chat_plan_receipt_guard import run
from backend.routes import worker_routes as routes
from backend.services.session import specialist_chat_progress_service as progress
from backend.services.session.chat_tool_diagnostics import inspect_envelope
from backend.services.session.specialist_chat_run_service import SpecialistChatRunService


@pytest.mark.parametrize('provider', ['openai_codex_oauth', 'claude_code'])
def test_protocol_failure_has_real_diagnostic_and_preserves_old_receipts(tmp_path, monkeypatch, provider):
    old = progress.new_state('old', 'chr_old')
    progress.start_call(str(tmp_path), 'roster:rw_test', old, 'project_files', {'operation': 'read'})
    progress.finish_call(str(tmp_path), 'roster:rw_test', old, {'ok': True, 'content': 'previous'})
    calls = []
    def stream(**kw):
        calls.append(1)
        return '{"tool":"submit_plan","args":"private bad value"}', []
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', stream)
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('Malformed response must not execute'))
    diagnostics = []
    answer = run(tmp_path, provider=provider, tool_diagnostics=diagnostics)
    assert len(calls) == 2
    assert 'args must be a JSON object' in answer and 'No tool was executed' in answer
    assert 'File history' not in answer and 'file operation' not in answer
    assert diagnostics[0]['code'] == 'invalid_tool_protocol'
    assert 'private bad value' not in json.dumps(diagnostics)
    assert progress.load(str(tmp_path), 'roster:rw_test')['progress_id'] == old['progress_id']
    stored = json.loads((progress._store(str(tmp_path), 'roster:rw_test') / 'latest_diagnostic.json').read_text())
    assert stored == diagnostics[0]


def test_format_repair_can_recover_without_reporting_failure(tmp_path, monkeypatch):
    responses = iter([('{', []), ('{"final":"Hello"}', [])])
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', lambda **kw: next(responses))
    monkeypatch.setattr(routes, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer'})
    diagnostic = []
    assert run(tmp_path, provider='openai_codex_oauth', tool_diagnostics=diagnostic) == 'Hello'
    assert diagnostic == []


def test_native_malformed_arguments_are_rejected_not_replaced_with_defaults(tmp_path, monkeypatch):
    responses = iter([('', [{'id': 'bad', 'function': {'name': 'project_tasks', 'arguments': '{'}}]),
                      ('The arguments were invalid; no operation was executed.', [])])
    monkeypatch.setattr(routes, '_stream_worker_chat_completion_round', lambda **kw: next(responses))
    monkeypatch.setattr(routes, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer'})
    monkeypatch.setattr(routes, '_execute_worker_tool', lambda **kw: pytest.fail('Do not execute malformed arguments'))
    assert 'arguments were invalid' in run(tmp_path)
    receipt = progress.load(str(tmp_path), 'roster:rw_test')['receipts'][0]
    assert receipt['result']['code'] == 'invalid_tool_arguments'
    assert receipt['result']['executed'] is False


def test_chat_run_is_failed_but_retains_explanation_and_diagnostic(tmp_path):
    service = SpecialistChatRunService()
    run_record = service.create(str(tmp_path), conversation_id='test', worker_type='test')
    result = {'content': 'Invalid tool format', 'chat_run_status': 'failed',
              'tool_call_diagnostic': {'reason': 'Tool args must be a JSON object'}}
    saved = service.complete(str(tmp_path), run_record['run_id'], result=result)
    assert saved['status'] == 'failed' and saved['result'] == result
    assert saved['error'] == result['tool_call_diagnostic']['reason']


@pytest.mark.parametrize('text,reason', [('', 'Invalid JSON'), ('[]', 'Expected one JSON object'),
    ('{"final":4}', 'must be a string'), ('{"args":{}}', 'exactly one'),
    ('{"final":"ok"} trailing', 'Unexpected content')])
def test_diagnostic_identifies_shape_without_logging_content(text, reason):
    assert reason in inspect_envelope(text)['reason']
