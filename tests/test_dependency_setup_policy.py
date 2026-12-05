"""Dependency setup authorization must not widen data or read-only tool access."""
from types import SimpleNamespace

import pytest

from backend.services.specialist.dependency_setup_policy import EXECUTION_POLICY, PLANNING_POLICY


@pytest.mark.parametrize('mapcore', [False, True])
def test_chat_planning_allows_setup_without_starting_it(monkeypatch, mapcore):
    from backend.routes import worker_routes as chat
    from backend.services.mapcore import binding
    monkeypatch.setattr(binding, 'resolve', lambda _: object() if mapcore else None)
    monkeypatch.setattr(chat, '_build_worker_tool_notes_block', lambda _: '')
    prompt = chat._build_worker_chat_system_prompt(worker_name='Robin', worker_type='R', worker_id=0,
        persona_prompt='Test persona.', folder='/project', task_text='', script_text='',
        skill_playbook='', include_runtime_environment=False)
    assert prompt.count(PLANNING_POLICY) == 1
    assert 'unless the researcher explicitly forbids it' in prompt
    assert 'read-only Chat/Quick Exec remains read-only' in prompt


@pytest.mark.parametrize('transport', ['json', 'native'])
@pytest.mark.parametrize('mode', ['project-execution', 'package-manager', 'studio'])
def test_custom_execution_builders_receive_policy_for_every_provider_and_surface(monkeypatch, transport, mode):
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    sent = []
    # No container/model/project writes. A custom builder cannot omit policy.
    ctx = SimpleNamespace(message_builder=lambda *a, **kw: [
        {'role': 'user', 'content': 'Resume from real receipts. UCell unavailable: report blocked.'}],
        protect_project=True, project_write_roots=['/workspace/project_data/outputs/task/.work/p1/a1'])
    def complete(messages, **kwargs):
        sent.extend(messages)
        return ('{"final":"done"}' if transport == 'json' else 'done'), None
    monkeypatch.setattr(agent, '_execute_tool', lambda *a: pytest.fail('Prompt construction cannot execute a tool'))
    reply, trace, stopped, _ = agent._run_loop(completer=complete, transport=transport,
        worker_id=0, worker=None, user_message='resume', roster_entry_id='', mode=mode,
        project_path='/project', ctx=ctx, max_steps=1, on_progress=lambda _: None,
        on_tool_event=lambda *a: None, should_stop=lambda: False)
    assert reply == 'done' and not trace and not stopped
    assert sum(row.get('content') == EXECUTION_POLICY for row in sent) == 1
    assert 'writes are allowed ONLY' in sent[0]['content']
    assert 'other tasks and .biolab' in sent[0]['content']
    assert 'explicit researcher instructions forbidding installation' in EXECUTION_POLICY
    assert 'EVERY installation/repair attempt' in EXECUTION_POLICY
    assert 'never add arguments absent from its schema' in EXECUTION_POLICY
    assert 'upgrade the entire environment' in EXECUTION_POLICY


def test_plan_schema_does_not_require_user_to_grant_installation_again():
    from backend.services.session.plan_submission_service import COMPACT_PLAN_SCHEMA
    from backend.services.biolab.worker.worker_agent_loop_service import TOOL_REGISTRY
    description = COMPACT_PLAN_SCHEMA['properties']['specialist_plan']['description']
    assert 'normal Run setup' in description and 'explicitly prohibits installation' in description
    assert not {'allow_runtime_package_install', 'auto_install_packages', 'authorization'} & COMPACT_PLAN_SCHEMA['properties'].keys()
    assert 'even if it fails' in TOOL_REGISTRY['run_shell']['description']


@pytest.mark.parametrize(('language', 'code'), [
    ('r', 'install.packages("UCell")'),
    ('shell', 'python3 -m pip install pandas'),
])
def test_readonly_chat_quick_exec_does_not_gain_install_permissions(language, code):
    from backend.services.biolab.worker import specialist_quick_exec_service as quick
    with pytest.raises(quick.QuickExecPolicyError):
        quick.validate_quick_exec(language=language, code=code)


def test_r_install_attempt_is_serialized_recorded_and_load_verified(monkeypatch):
    from contextlib import contextmanager
    from backend.services.biolab.worker import worker_agent_loop_service as agent
    from backend.services.specialist import runtime_environment_service as environment
    events = []
    before = {'packages': []}
    after = {'packages': [{'package_name': 'UCell', 'package_type': 'r', 'version': 'test'}]}
    snapshots = iter([before, after])
    @contextmanager
    def locked(ctx):
        events.append('locked')
        yield
        events.append('unlocked')
    monkeypatch.setattr(environment, 'package_lock', locked)
    monkeypatch.setattr(environment, 'inventory', lambda _: next(snapshots))
    def record(ctx, first, last):
        assert (first, last) == (before, after)
        events.append('recorded')
        return environment.changed_packages(first, last)
    monkeypatch.setattr(environment, 'record_change', record)
    def verify(container, changes, inventory):
        assert changes[0]['name'] == 'UCell' and inventory == after
        events.append('verified')
        return []
    monkeypatch.setattr(environment, 'verify_r_changes', verify)
    monkeypatch.setattr(agent, '_stream_shell', lambda *a: (0, 'local fixture install succeeded'))
    ctx = agent._ToolContext(container=object(), worker_id=0, pidfile=None, on_output=lambda _: None,
        specialist_instance_id='spi_test')
    args = {'command': 'test install command; not executed', 'environment_effect': 'changed'}
    code, _ = agent._tool_run_shell(ctx, args)
    assert code == 0 and events == ['locked', 'recorded', 'verified', 'unlocked']
    assert agent._tool_effects_for_context(ctx, 'run_shell', args, code)['environment_changed'] is True
