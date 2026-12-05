import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from backend.services.biolab import project_task_context_service as context
from backend.services.files import task_bundle_service as bundles

pytestmark = pytest.mark.usefixtures('approve_chat_plan_review')


def seed(project, worker=1, task='T011', **overrides):
    action = dict(action_id=f'act_{worker}', task_no=task, version=1, status='completed',
                  title=f'Result from Specialist {worker}', output_dir=f'outputs/{task}',
                  execution_run_id=f'run_{worker}', output_files=[f'outputs/{task}/report.md'],
                  summary='Recorded completion', updated_at='2026-09-09T01:00:00Z', **overrides)
    # Only test fixture writes. Runtime index must not mutate these files.
    session = dict(session_id=f'exec_{worker}', specialist_instance_id=f'spi_{worker}',
                   worker_id=worker, worker_type='Test', actions=[action], current_action=action)
    path = project / '.biolab/sessions/execution' / session['session_id'] / 'session.json'
    bundles.write_json(path, session)
    return action, path


def test_paused_progress_visible_to_chat_without_side_effects(tmp_path):
    _, path = seed(tmp_path)
    raw = bundles.read_json(path)
    raw["actions"][0].update(status="running", pause_state="paused", pause_requested=True,
        tool_calls=[{"sequence": 1, "tool": "read_file", "status": "completed", "result": "private large body"}])
    bundles.write_json(path, raw)
    before = path.read_bytes()
    item = context.query_project_tasks(str(tmp_path), query="T011")["tasks"][0]
    assert item["pause_state"] == "paused"
    assert item["progress"]["tool_calls_recorded"] == 1
    assert item["progress"]["last_tool_call"]["tool"] == "read_file"
    assert "private large body" not in json.dumps(item)
    assert path.read_bytes() == before


def test_shared_context_covers_all_specialists_not_stale_flow(tmp_path):
    robin, _ = seed(tmp_path)
    cnv, _ = seed(tmp_path, worker=2, task='T013')
    stale = tmp_path / '.biolab/plan.json'
    bundles.write_json(stale, {'nodes': [{'id': 'old', 'label': 'T012 accepted not started'}]})
    before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob('*') if p.is_file()}
    prompt = context.render_project_task_context(str(tmp_path))
    assert 'T011' in prompt and 'T013' in prompt and 'T012' not in prompt
    reply = context.query_project_tasks(str(tmp_path), query='T013')
    assert reply['tasks'][0]['specialist_instance_id'] == 'spi_2'
    assert reply['tasks'][0]['output_files'] == ['outputs/T013/report.md']
    assert not reply['tasks'][0]['output_directory_exists']
    assert before == {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in tmp_path.rglob('*') if p.is_file()}


def test_live_cache_refresh_isolated_project_and_untrusted_card(tmp_path):
    project = tmp_path / 'one'
    action, file = seed(project)
    other = tmp_path / 'two'
    seed(other, worker=2, task='T013')
    assert context.query_project_tasks(str(project), query='T013')['total'] == 0
    assert context.query_project_tasks(str(project), query='T011')['tasks'][0]['status'] == 'completed'
    raw = bundles.read_json(file)
    raw['actions'][0]['status'] = 'cancelled'
    bundles.write_json(file, raw)
    bundles.write_json(project / 'outputs/T011/task_card.json', {'status': 'completed'})
    assert context.query_project_tasks(str(project), query='T011')['tasks'][0]['status'] == 'cancelled'


def test_cancelled_update_keeps_completed_receipt_deleted_task_hidden(tmp_path):
    action, file = seed(tmp_path)
    old = {**action, 'output_dir': 'outputs/T011/runs/001'}
    raw = bundles.read_json(file)
    raw['actions'][0].update(status='cancelled', execution_run_id='run_new', output_dir='outputs/T011/runs/002')
    bundles.write_json(file, raw)
    state = dict(action_id=action['action_id'], root_dir='outputs/T011', deleted=False, runs=[old])
    bundles.write_json(bundles._state_path(str(tmp_path), action['action_id']), state)
    bundles.write_json(bundles._store(str(tmp_path)) / action['action_id'] / 'runs/run_1.json', old)
    reply = context.query_project_tasks(str(tmp_path), query='T011')
    assert reply['tasks'][0]['status'] == 'cancelled'
    assert reply['tasks'][0]['completed_run']['output_dir'] == 'outputs/T011/runs/001'
    detail = context.query_project_tasks(str(tmp_path), query='T011', execution_run_id='run_1')
    assert detail['tasks'][0]['selected_output_dir'] == 'outputs/T011/runs/001'
    bundles.write_json(bundles._state_path(str(tmp_path), action['action_id']), {**state, 'deleted': True})
    assert context.query_project_tasks(str(tmp_path))['total'] == 0


def test_ambiguous_number_does_not_select_arbitrary_action(tmp_path):
    seed(tmp_path)
    seed(tmp_path, worker=2)
    result = context.query_project_tasks(str(tmp_path), query='T011')
    assert result['total'] == 2
    assert all('selected_execution_run_id' not in r for r in result['tasks'])
    assert context.query_project_tasks(str(tmp_path), query='act_2')['total'] == 1


def test_pagination_outputs_and_run_path_safety(tmp_path):
    for i in range(9):
        seed(tmp_path, worker=i, task=f'T{i:03d}')
    first = context.query_project_tasks(str(tmp_path))
    assert first['total'] == 9 and first['next_offset'] == 5
    second = context.query_project_tasks(str(tmp_path), offset=first['next_offset'])
    assert len(second['tasks']) == 4 and 'next_offset' not in second
    path = tmp_path / '.biolab/sessions/execution/exec_0/session.json'
    raw = bundles.read_json(path)
    outputs = [f'outputs/T000/{i}_' + 'x' * 180 + '.csv' for i in range(65)]
    raw['actions'][0]['output_files'] = outputs + ['../../secret', '/etc/passwd']
    raw['private_auth'] = 'NEVER_PUBLISH'
    bundles.write_json(path, raw)
    seen, offset = [], 0
    while True:
        result = context.query_project_tasks(str(tmp_path), query='T000', output_offset=offset)
        encoded = json.dumps(result, ensure_ascii=False)
        assert len(encoded) < 7800 and 'NEVER_PUBLISH' not in encoded and '/etc/passwd' not in encoded
        seen.extend(result['tasks'][0]['output_files'])
        if 'next_output_offset' not in result:
            break
        offset = result['next_output_offset']
    assert seen == outputs
    with pytest.raises(ValueError):
        context.query_project_tasks(str(tmp_path), query='T000', execution_run_id='../../escape')


def test_empty_project_read_does_not_create_metadata(tmp_path):
    assert context.query_project_tasks(str(tmp_path))['total'] == 0
    assert not list(tmp_path.iterdir())


def test_tool_registered_for_chat_and_loop_and_preserves_json(tmp_path):
    from backend.routes import worker_routes as routes
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    seed(tmp_path, worker=2, task='T013')
    names = [t['function']['name'] for t in routes._worker_chat_control_tools()]
    assert 'query_project_tasks' in names
    result = routes._execute_worker_tool(tool_name='query_project_tasks', tool_args={'query': 'T013'},
        current_folder=str(tmp_path), worker_type='Test', worker_name='Robin', worker_id=1, specialist_instance_id='spi_1')
    assert result['tasks'][0]['worker_id'] == 2
    ctx = loop._ToolContext(container=None, worker_id=1, pidfile=None, on_output=lambda *a: None, project_path=str(tmp_path))
    code, text = loop._execute_tool(ctx, 'query_project_tasks', {'query': 'T013'})
    assert code == 0 and json.loads(text) == result
    result['note'] = 'x' * 5000
    assert json.loads(routes._serialize_worker_tool_result(result)) == result
    assert 'T013' in routes._build_worker_project_awareness_with_files(str(tmp_path), {'nodes': [{'id': 'stale'}]})


@pytest.mark.parametrize('provider', ['openai', 'openai_codex_oauth'])
def test_chat_query_result_returns_to_model_in_both_transports(tmp_path, provider):
    from backend.routes import worker_routes as routes
    seed(tmp_path, worker=2, task='T013')
    requests = []

    class Completions:
        def create(self, **kwargs):
            requests.append(kwargs)
            if len(requests) == 1:
                if provider == 'openai_codex_oauth':
                    message = SimpleNamespace(content=json.dumps({'tool': 'query_project_tasks', 'args': {'query': 'T013'}}), tool_calls=None)
                else:
                    message = SimpleNamespace(content='', tool_calls=[SimpleNamespace(id='query_1', type='function',
                        function=SimpleNamespace(name='query_project_tasks', arguments='{"query":"T013"}'))])
            else:
                assert any('outputs/T013/report.md' in str(m.get('content')) for m in kwargs['messages'])
                message = SimpleNamespace(content=json.dumps({'final': 'T013 located'}) if provider == 'openai_codex_oauth' else 'T013 located', tool_calls=None)
            return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    reply = routes._run_worker_chat_completion(
        client=SimpleNamespace(chat=SimpleNamespace(completions=Completions())), model_name='test',
        messages=[{'role': 'user', 'content': '请查 T013'}], current_folder=str(tmp_path),
        worker_type='Test', worker_name='Robin', worker_id=1, specialist_instance_id='spi_1',
        provider_type=provider, user_message='请查 T013')
    assert 'T013 located' in reply and len(requests) == 2


def test_execution_prompt_uses_same_index_without_merging_chat(monkeypatch, tmp_path):
    from backend.services.biolab.worker import worker_agent_loop_service as loop
    seed(tmp_path, worker=2, task='T013')
    monkeypatch.setattr(loop, 'build_agent_session_system_prompt', lambda *a, **k: 'Base')
    monkeypatch.setattr(loop, 'load_agent_session_messages', lambda *a, **k: [])
    messages = loop._build_messages(None, 1, 'roster_1', 'project-execution', str(tmp_path), 'Use T013', transport='native')
    assert 'T013' in messages[0]['content']
    assert 'Shared Project Task Index' in messages[0]['content']
