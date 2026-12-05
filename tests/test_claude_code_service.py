import json
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace as NS

import pytest

from backend.services.shared import claude_code_service as cli
from backend.services.shared import openai_client_service as clients
from backend.services.shared import model_provider_probe as probes
from test_model_provider_settings import isolated, api


@pytest.fixture
def native(monkeypatch, tmp_path):
    from backend.services.shared import native_model_session
    from backend.services.shared.native_process_pool import PROCESS_POOL
    monkeypatch.setattr(native_model_session, 'ROOT', tmp_path / 'native-state')
    monkeypatch.setattr(native_model_session, 'work_root', lambda: tmp_path / 'native-work')
    PROCESS_POOL.close()
    fixture = Path(__file__).parent / 'fixtures' / 'fake_claude_code.py'
    processes, launches = [], []
    def spawn(provider, args, cwd):
        env = cli.cli_env(provider)
        launches.append((args, cwd, env))
        proc = subprocess.Popen([sys.executable, str(fixture), *args], cwd=cwd, env=env,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            bufsize=1, start_new_session=sys.platform != 'win32')
        processes.append(proc)
        return proc
    monkeypatch.setattr(cli, '_spawn', spawn)
    provider = {'provider_type':'claude_code', 'claude_config_dir':str(tmp_path / 'native-login')}
    yield provider, processes, launches
    PROCESS_POOL.close()
    for proc in processes:
        cli._terminate(proc)
    for record in cli._sessions.values():
        if record['state'] == 'running':
            cli.cancel_login(record['session_id'])


def wait_status(sid, state):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = cli.login_status(sid)
        if result.get('state') == state:
            return result
        time.sleep(.02)
    pytest.fail(f'No {state} login receipt')


def test_cli_owns_login_refresh_and_logout_without_token_import(native):
    p, processes, launches = native
    status = cli.auth_status(p)
    assert status['ok'] and not status['logged_in']
    assert 'never-expose' not in json.dumps(status)
    login = cli.start_login(p)
    sid = login['session_id']
    assert cli.start_login(p)['session_id'] == sid, 'One login process per configuration directory'
    deadline = time.monotonic() + 3
    while not cli.login_status(sid).get('verification_url') and time.monotonic() < deadline:
        time.sleep(.02)
    assert cli.login_status(sid)['verification_url'].startswith('https://claude.com/')
    result = cli.submit_login_code(sid, 'AUTH-CODE-FIXTURE')
    assert 'AUTH-CODE' not in json.dumps(result)
    result = wait_status(sid, 'success')
    assert result['ok'] and result['logged_in'] and result['verification_url'] is None
    assert cli.auth_status(p)['logged_in']
    assert cli.logout(p)['ok'] and not cli.auth_status(p)['logged_in']
    assert all(proc.poll() is not None for proc in processes)


def test_cancel_and_invalid_code_never_claim_login_success(native):
    p, processes, _ = native
    sid = cli.start_login(p)['session_id']
    with pytest.raises(ValueError, match='authorization code'):
        cli.submit_login_code(sid, 'new\ncommand')
    assert cli.cancel_login(sid)['state'] == 'cancelled'
    assert not cli.auth_status(p)['logged_in']
    with pytest.raises(ValueError, match='active'):
        cli.submit_login_code(sid, 'AUTH-CODE-FIXTURE')


def test_failed_reauthentication_does_not_claim_success_from_old_account(native):
    p, _, _ = native
    sid = cli.start_login(p)['session_id']
    cli.submit_login_code(sid, 'AUTH-CODE-FIXTURE')
    wait_status(sid, 'success')
    sid = cli.start_login(p)['session_id']
    cli.submit_login_code(sid, 'INVALID-CODE-FIXTURE')
    result = wait_status(sid, 'error')
    assert not result['ok'] and result['return_code'] == 1
    assert cli.auth_status(p)['logged_in'], 'The previously signed-in account was not logged out'


def test_missing_official_executable_is_actionable(monkeypatch):
    monkeypatch.setattr(cli.shutil, 'which', lambda _: None)
    assert cli.auth_status({})['installed'] is False
    with pytest.raises(RuntimeError, match='not installed'):
        cli.cli_command({})


def test_route_environment_never_inherits_api_key_or_cloud_auth(native, monkeypatch):
    p, _, _ = native
    for key in ['ANTHROPIC_API_KEY','ANTHROPIC_AUTH_TOKEN','CLAUDE_CODE_OAUTH_TOKEN',
                'CLAUDE_CODE_USE_BEDROCK','OPENAI_API_KEY','AWS_SECRET_ACCESS_KEY','APP_SECRET']:
        monkeypatch.setenv(key, 'must-not-leak')
    assert 'must-not-leak' not in json.dumps(cli.cli_env(p))
    assert cli.cli_env(p)['CLAUDE_CONFIG_DIR'] == p['claude_config_dir']


def test_native_menu_no_prompt_no_inference_and_reaped_process(native):
    p, processes, launches = native
    result = cli.model_catalog(p)
    assert result['models'] == ['sonnet','opus'] and not result['availability_verified']
    assert '--model' not in launches[-1][0]
    assert processes[-1].poll() is not None


def test_transport_streams_but_no_native_tools_hooks_or_project_context(native):
    p, processes, launches = native
    partial, progress, callbacks = [], [], []
    client = clients.create_openai_client_from_provider(p)
    result = client.chat.completions.create(model='sonnet', messages=[
        {'role':'system','content':'host system'}, {'role':'user','content':'host turn'}],
        _syrbiogpt_on_text_delta=lambda d,t: partial.append((d,t)),
        _syrbiogpt_on_request_progress=progress.append,
        _syrbiogpt_register_cancel_callback=callbacks.append)
    assert result.choices[0].message.content == 'PROBE_OK'
    assert partial == [('PROBE_OK','PROBE_OK')] and callbacks and progress
    assert len([p for p in progress if p.get('phase') == 'streaming']) == 1
    args, cwd, _ = launches[-1]
    assert args[args.index('--tools')+1] == ''
    assert args[args.index('--disallowedTools')+1] == '*'
    assert '--bare' not in args and '--dangerously-skip-permissions' not in args
    assert '--no-session-persistence' in args and '--strict-mcp-config' in args
    assert not Path(cwd).exists() and processes[-1].poll() is not None


def test_bound_conversation_uses_explicit_resume_and_latest_system_without_enabling_native_tools(native, monkeypatch, tmp_path):
    from backend.services.shared import native_model_session as state
    monkeypatch.setattr(state, 'ROOT', tmp_path / 'resume')
    provider, _, launches = native
    system_prompts = []
    spawn = cli._spawn
    def record_prompt(provider, args, cwd):
        system_prompts.append(Path(args[args.index('--system-prompt-file') + 1]).read_text())
        return spawn(provider, args, cwd)
    monkeypatch.setattr(cli, '_spawn', record_prompt)
    kwargs = {'model': 'sonnet', 'messages': [
        {'role': 'system', 'content': 'current rules'}, {'role': 'user', 'content': 'first request'}],
        '_syrbiogpt_session': {'scope': ['project-a', 'chat-a', 'generation-a'], 'turn_id': 'turn-one'}}
    a = cli.ClaudeCodeClient(provider).create(**kwargs)
    first_args = launches[-1][0]
    sid = first_args[first_args.index('--session-id') + 1]
    kwargs['messages'] += [{'role': 'assistant', 'content': a.choices[0].message.content},
                          {'role': 'user', 'content': 'next request'}]
    kwargs['messages'][0]['content'] = 'updated project awareness'
    kwargs['_syrbiogpt_session']['turn_id'] = 'turn-two'
    cli.ClaudeCodeClient(provider).create(**kwargs)
    second_args, cwd, _ = launches[-1]
    assert second_args[second_args.index('--resume') + 1] == sid
    assert '--no-session-persistence' not in second_args
    assert second_args[second_args.index('--tools') + 1] == ''
    assert 'updated project awareness' in system_prompts[-1]
    assert (Path(cwd) / 'system.txt').is_file(), 'Retained process keeps its native cwd alive'


def test_chat_mixed_text_repairs_through_real_cli_transport_and_resumes_after_valid_tool(native, monkeypatch, tmp_path):
    from backend.routes import worker_routes as routes
    from backend.services.shared import native_model_session as state
    monkeypatch.setattr(state, 'ROOT', tmp_path / 'resume')
    monkeypatch.setattr(state, 'work_root', lambda: tmp_path / 'cli-work')
    provider, processes, launches = native
    monkeypatch.setattr(routes, '_worker_chat_control_tools', lambda *a: [{
        'type':'function', 'function':{'name':'quick_exec','parameters':{'type':'object'}}}])
    monkeypatch.setattr(routes, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step':'answer'})
    executed, partials, diagnostics = [], [], []
    def execute(**kwargs):
        executed.append(kwargs)
        return {'ok':True, 'content':'MIXED_TOOL_EXECUTED_ONCE'}
    monkeypatch.setattr(routes, '_execute_worker_tool', execute)
    answer = routes._run_worker_chat_completion(
        client=cli.ClaudeCodeClient(provider), model_name='chat-mixed-loop', provider_type='claude_code',
        messages=[{'role':'user','content':'Inspect current inputs before planning.'}],
        user_message='Inspect current inputs before planning.', current_folder=str(tmp_path),
        worker_id=239, worker_name='Robin', worker_type='test', specialist_instance_id='spi_test',
        chat_run_id='chr_cli_mixed', on_partial=partials.append, tool_diagnostics=diagnostics)
    assert answer == 'Checked inputs; no formal analysis started.'
    assert len(executed) == 1 and executed[0]['tool_name'] == 'quick_exec'
    assert executed[0]['tool_args']['code'] == 'pwd'
    assert len(launches) == 3 and '--resume' in launches[-1][0]
    assert all(args[args.index('--tools') + 1] == '' for args, _, _ in launches)
    assert all(proc.poll() is not None for proc in processes[:-1])
    assert processes[-1].poll() is None, 'Successful scope remains idle until TTL recycling'
    assert partials == [answer] and not diagnostics


@pytest.mark.parametrize('model,error', [('error','Not logged in'), ('truncated','without a model result'),
                                       ('native-tool','Unexpected native')])
def test_failure_does_not_fall_back_to_api_or_execute_cli_tool(native, model, error):
    p, processes, _ = native
    with pytest.raises(RuntimeError, match=error):
        cli.ClaudeCodeClient(p).create(model=model, messages=[])
    assert processes[-1].poll() is not None


def test_cancel_interrupts_waiting_subprocess_immediately(native):
    p, processes, _ = native
    event = threading.Event()
    timer = threading.Timer(.2, event.set)
    timer.start()
    start = time.monotonic()
    with pytest.raises(InterruptedError):
        cli.ClaudeCodeClient(p).create(model='wait', messages=[], _syrbiogpt_cancel_event=event)
    assert time.monotonic() - start < 3 and processes[-1].poll() is not None


def test_settings_and_auth_endpoints_preserve_default_and_no_tokens(isolated, native):
    p, _, _ = native
    http = api()
    prior = http.get('/api/settings').get_json()['data']['model_routes']
    saved = http.put('/api/settings', json={'model_providers':{'code':{**p,'enabled':True}}}).get_json()['data']
    assert saved['model_routes'] == prior
    assert saved['model_providers']['code']['api_key_source'] == 'none'
    assert saved['model_providers']['code']['claude_config_dir'] == p['claude_config_dir']
    assert http.post('/api/settings/model-providers/claude-code/status', json={'provider_id':'code'}).get_json()['data']['installed']
    login = http.post('/api/settings/model-providers/claude-code/login', json={'provider_id':'code'}).get_json()['data']
    sid = login['session_id']
    receipt = http.post(f'/api/settings/model-providers/claude-code/login/{sid}/code', json={'code':'AUTH-CODE-FIXTURE'}).get_json()['data']
    assert 'AUTH-CODE' not in json.dumps(receipt)
    wait_status(sid,'success')
    assert http.get(f'/api/settings/model-providers/claude-code/login/{sid}').get_json()['data']['ok']
    assert http.get('/api/settings').get_json()['data']['model_routes'] == prior
    assert http.post('/api/settings/model-providers/claude-code/login', json={'provider':{'provider_type':'anthropic'}}).get_json()['data']['ok'] is False


def test_chat_and_task_agent_share_json_transport_and_cancellation(native):
    from backend.routes.worker_routes import _stream_worker_chat_completion_round
    from backend.services.biolab.worker.worker_agent_loop_service import _select_transport_and_completer
    p, _, _ = native
    client = cli.ClaudeCodeClient(p)
    protocol, complete = _select_transport_and_completer({'provider_type':'claude_code','model':'sonnet','client':client})
    assert protocol == 'json' and complete.codex_oauth
    assert complete([],use_tools=False) == ('PROBE_OK',None)
    content, calls = _stream_worker_chat_completion_round(client=client,
        kwargs={'model':'sonnet','messages':[]},cancel_event=None,chat_run_id='fixture',
        register_cancel_callback=lambda f: None)
    assert content == 'PROBE_OK' and calls == []


def test_probe_uses_host_json_round_trip_not_native_cli_tools(monkeypatch):
    from test_model_provider_settings import FakeClient, text
    client = FakeClient([text(),text('{"tool":"probe_echo","args":{"value":"PROBE_OK"}}'),text('{"final":"PROBE_OK"}')])
    monkeypatch.setattr(probes,'_client',lambda *a: client)
    result = probes.probe_model_provider({'provider_type':'claude_code'},'', 'sonnet')
    assert result['ok'] and result['tool_protocol'] == 'json'
    assert all('tools' not in request for request in client.requests)


def test_prompt_isolated_from_native_path_expansion_and_has_actual_image():
    from backend.services.shared.model_provider_probe import _red_square
    system, content = cli._prompt([{'role':'system','content':'my rules'},
        {'role':'user','content':[{'type':'text','text':'Read @/private/file'},
         {'type':'image_url','image_url':{'url':_red_square()}}]}])
    assert 'my rules' in system and '@/private/file' not in content[0]['text']
    assert 'Read @/private/file' in json.loads(content[0]['text'])[0]['content']
    assert content[1]['type'] == 'image' and content[1]['source']['type'] == 'base64'


def test_run_binding_keeps_cli_configuration_without_credentials(isolated, monkeypatch):
    provider = {'provider_type':'claude_code','claude_config_dir':'instance/claude-code','command':'claude'}
    monkeypatch.setattr(clients,'resolve_model_route',lambda role: {'provider_id':'code', 'provider':provider,'model':'sonnet'})
    binding = clients.snapshot_model_route('worker')
    assert binding['provider']['claude_config_dir'] == 'instance/claude-code'
    route = clients.resolve_openai_route('worker',binding=binding)
    assert isinstance(route['client'],cli.ClaudeCodeClient) and route['model'] == 'sonnet'
    assert route['has_api_key'] and 'api_key' not in binding['provider']


@pytest.mark.parametrize('surface', ['chat', 'task-agent'])
def test_actual_tool_loops_preserve_bound_claude_response_history(native, monkeypatch, tmp_path, surface):
    from backend.services.shared import native_model_session as state
    from backend.services.mapcore import binding
    from backend.routes import worker_routes as chat
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    monkeypatch.setattr(state, 'ROOT', tmp_path / 'cursors')
    monkeypatch.setattr(binding, 'resolve', lambda *a, **kw: None)
    provider, _, launches = native
    messages = [{'role': 'user', 'content': 'inspect'}]
    if surface == 'chat':
        monkeypatch.setattr(chat, '_worker_chat_control_tools', lambda *a: [{'type': 'function', 'function': {
            'name': 'read_file', 'parameters': {'type': 'object', 'properties': {'path': {'type': 'string'}}}}}])
        monkeypatch.setattr(chat, '_execute_worker_tool', lambda **kw: {'ok': True, 'content': 'TOOL_RESULT_OK'})
        monkeypatch.setattr(chat, '_review_worker_chat_plan_outcome', lambda **kw: {'next_step': 'answer', 'claims': [], 'reason': 'verified'})
        reply = chat._run_worker_chat_completion(client=cli.ClaudeCodeClient(provider), model_name='tool-loop',
            messages=messages, current_folder=str(tmp_path), worker_type='R', worker_name='Robin', worker_id=239,
            provider_type='claude_code', user_message='inspect', chat_run_id='chr_fixture')
    else:
        complete = agent._OpenAICompleter(cli.ClaudeCodeClient(provider), 'tool-loop', codex_oauth=True,
            request_options={'_syrbiogpt_session': {'scope': 'task', 'turn_id': 'one'}})
        monkeypatch.setattr(agent, '_build_messages', lambda *a, **kw: messages)
        monkeypatch.setattr(agent, '_execute_tool', lambda *a, **kw: (0, 'TOOL_RESULT_OK'))
        reply, trace, stopped, _ = agent._run_loop(completer=complete, transport='json', worker_id=239,
            worker=None, user_message='inspect', roster_entry_id='r', mode='project-execution',
            project_path=str(tmp_path), ctx=object(), max_steps=4, on_progress=lambda _: None,
            on_tool_event=lambda *a: None, should_stop=lambda: False)
        assert len(trace) == 1 and not stopped
    assert reply == 'done'
    cursor = json.loads(next((tmp_path / 'cursors').glob('*/cursor.json')).read_text())
    assert cursor['last_delivery']['resumed'] and cursor['last_delivery']['messages_sent'] == 1
    assert len(cursor['native_sessions']) == 1
    assert len(launches) == 1, 'Both model turns must use the same native process'


@pytest.fixture
def bound_native(native, monkeypatch, tmp_path):
    from backend.services.shared import native_model_session as state
    monkeypatch.setattr(state, 'ROOT', tmp_path / 'cursors')
    monkeypatch.setattr(state, 'work_root', lambda: tmp_path / 'work')
    kwargs = {'model': 'sonnet', 'messages': [{'role': 'system', 'content': 'frozen rules'},
                                          {'role': 'user', 'content': 'first request'}],
              '_syrbiogpt_session': {'scope': ['project-a', 'run-a'], 'turn_id': 'one'}}
    return (*native, kwargs)


def advance(kwargs, request='next request'):
    kwargs['messages'].extend([{'role': 'assistant', 'content': 'PROBE_OK'},
                               {'role': 'user', 'content': request}])


def test_bound_native_reuses_pid_and_fresh_frame_reader_timeout(bound_native):
    provider, processes, launches, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    partials = []
    kwargs['_syrbiogpt_on_text_delta'] = lambda delta, text: partials.append(text)
    assert client.create(**kwargs).choices[0].message.content == 'PROBE_OK'
    first_pid = processes[0].pid
    advance(kwargs)
    assert client.create(**kwargs).choices[0].message.content == 'PROBE_OK'
    advance(kwargs)
    assert client.create(**kwargs).choices[0].message.content == 'PROBE_OK'
    assert len(launches) == len(processes) == 1 and processes[0].pid == first_pid
    assert processes[0].poll() is None and partials == ['PROBE_OK'] * 3
    assert '--max-turns' not in launches[0][0]
    assert '--disallowedTools' in launches[0][0]


def test_stale_cancel_callback_does_not_terminate_a_later_turn(bound_native):
    provider, processes, _, kwargs = bound_native
    callbacks = []
    kwargs['_syrbiogpt_register_cancel_callback'] = callbacks.append
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    callbacks[0]()
    assert processes[0].poll() is None
    advance(kwargs)
    client.create(**kwargs)
    callbacks[0]()
    assert len(processes) == 1 and processes[0].poll() is None


def test_cancel_reused_native_process_does_not_kill_another_scope(bound_native):
    from copy import deepcopy
    provider, processes, _, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    other = deepcopy(kwargs)
    other['_syrbiogpt_session']['scope'] = ['project-b', 'run-b']
    client.create(**other)
    other_pid = processes[-1]
    advance(kwargs, 'WAIT_THIS_TURN')
    cancel = threading.Event()
    timer = threading.Timer(.2, cancel.set)
    timer.start()
    try:
        with pytest.raises(InterruptedError):
            client.create(**kwargs, _syrbiogpt_cancel_event=cancel)
    finally:
        timer.cancel()
    assert processes[0].poll() is not None and other_pid.poll() is None
    advance(other)
    client.create(**other)
    assert len(processes) == 2 and other_pid.poll() is None


def test_reused_native_request_timeout_evicts_process_and_rebuilds_from_host_context(bound_native):
    provider, processes, launches, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    first_id = launches[0][0][launches[0][0].index('--session-id') + 1]
    advance(kwargs, 'WAIT_THIS_TURN')
    with pytest.raises(TimeoutError):
        client.create(**kwargs, timeout=.15)
    assert len(processes) == 1 and processes[0].poll() is not None
    # The uncertain reply is never accepted as part of native history.
    kwargs['messages'][-1]['content'] = 'retry the model request from known host history'
    client.create(**kwargs)
    args = launches[-1][0]
    assert '--session-id' in args and args[args.index('--session-id') + 1] != first_id


def test_process_death_between_successful_turns_uses_durable_resume_without_tool_replay(bound_native):
    provider, processes, launches, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    first_id = launches[0][0][launches[0][0].index('--session-id') + 1]
    cli._terminate(processes[0])
    advance(kwargs)
    client.create(**kwargs)
    assert len(processes) == 2
    assert launches[-1][0][launches[-1][0].index('--resume') + 1] == first_id


def test_rewriting_host_history_invalidates_retained_process(bound_native):
    provider, processes, launches, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    first_id = launches[0][0][launches[0][0].index('--session-id') + 1]
    kwargs['messages'][-1]['content'] = 'rewritten request, not the earlier conversation'
    client.create(**kwargs)
    assert processes[0].poll() is not None and len(processes) == 2
    args = launches[-1][0]
    assert '--session-id' in args and args[args.index('--session-id') + 1] != first_id


def test_proxy_configuration_change_restarts_process_with_same_resume_cursor(bound_native, monkeypatch):
    provider, processes, launches, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    original_env = cli.cli_env
    monkeypatch.setattr(cli, 'cli_env', lambda provider: {**original_env(provider), 'HTTPS_PROXY': 'http://new-proxy.invalid:7890'})
    advance(kwargs)
    client.create(**kwargs)
    assert len(processes) == 2 and processes[0].poll() is not None
    assert '--resume' in launches[-1][0]


def test_idle_native_process_recycled_and_next_request_resumes(bound_native):
    from backend.services.shared.native_process_pool import PROCESS_POOL
    provider, processes, launches, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    for entry in PROCESS_POOL._entries.values():
        entry.touched -= PROCESS_POOL.ttl + 1
    PROCESS_POOL.reap()
    assert processes[0].poll() is not None
    advance(kwargs)
    client.create(**kwargs)
    assert len(processes) == 2 and '--resume' in launches[-1][0]


@pytest.mark.parametrize('endpoint', ['start_login', 'logout'])
def test_authentication_change_retires_active_claude_lease_without_aborting_it(bound_native, endpoint):
    from backend.services.shared.native_process_pool import cursor_checkpoint
    provider, processes, _, kwargs = bound_native
    with cli._conversation(provider, kwargs) as (cwd, cursor):
        cursor.bind_session(cursor.session_id)
        with cli._model_process(provider, cwd=cwd, cursor=cursor, system='rules', model='sonnet') as (proc, lease):
            getattr(cli, endpoint)(provider)
            assert proc.poll() is None, 'Changing login must not abruptly kill in-flight work'
            lease.retain(cursor_checkpoint(cursor))
        assert proc.poll() is not None, 'Old authenticated process must not return to idle pool'


def test_auth_generation_changed_by_another_worker_invalidates_idle_claude_pid(bound_native):
    from backend.services.shared.native_auth_generation import bump_generation
    provider, processes, launches, kwargs = bound_native
    client = cli.ClaudeCodeClient(provider)
    client.create(**kwargs)
    # No call to this worker's pool.retire_matching: simulate another process
    # changing the shared marker while our old model PID remains idle.
    bump_generation('claude_code', cli.config_dir(provider))
    assert processes[0].poll() is None
    advance(kwargs)
    client.create(**kwargs)
    assert len(processes) == 2 and processes[0].poll() is not None
    assert '--resume' in launches[-1][0]
