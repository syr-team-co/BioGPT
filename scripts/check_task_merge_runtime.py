"""Docker durable-runner smoke: only a newly allocated /app/tmp fixture is used."""
import json
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts.check_file_change_runtime import wait
from backend.services.files import task_bundle_service as bundles
from backend.services.files import project_chat_file_service as files
from backend.services.biolab.worker import worker_execution_session_service as sessions
from backend.services.session.project_task_tool_service import project_tasks
from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json


def main():
    base = Path('/app/tmp')
    base.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix='task-merge-smoke-', dir=base)).resolve()
    assert root.parent == base.resolve() and root.name.startswith('task-merge-smoke-')
    project = str(root)
    actions = []
    for n, status in [(991, 'failed'), (992, 'completed')]:
        session = sessions.propose_execution_action(project, worker_id=n, worker_type='Python', specialist_instance_id=f'smoke_{n}',
            action={'title': f'Smoke {n}', 'instruction': 'Temporary task merge fixture', 'execution_mode': 'tool_loop',
                    'specialist_plan': ['Inspect fixture'], 'code_provenance': {'mode': 'self_written'},
                    'inputs': [], 'expected_outputs': ['tables/result.txt'], 'completion_criteria': ['Fixture readable']})
        action = session['current_action']
        session = sessions.confirm_execution_action(project, session['session_id'], action['action_id'],
            expected_action_version=action['version'], expected_action_hash=action['action_hash'])
        action = session['current_action']
        (root / action['expected_outputs'][0]).write_text(str(n))
        session = sessions.update_execution_action_status(project, session['session_id'], action['action_id'], status=status,
            execution_run_id=action['execution_run_id'], output_files=action['expected_outputs'], summary='Fixture only')
        actions.append(session['current_action'])
    target, source = actions
    planned = project_tasks(project, scope_key='project', specialist_instance_id='smoke', operation='merge',
        target_action_id=target['action_id'], source_action_id=source['action_id'],
        expected_target_version=target['version'], expected_source_version=source['version'], reason='Disposable smoke test')
    assert files.decide(project, 'project', planned['operation_id'], approve=True)['status'] == 'queued'
    done = wait(project, planned['operation_id'])
    assert not (root / source['task_root_dir']).exists()
    assert len(bundles.history(project, target['action_id'])) == 2
    plan = load_plan_json(project)
    nodes = {n['id']: n for n in plan['nodes']}
    assert nodes[source['action_id']]['deleted']
    assert nodes[target['action_id']]['action_status'] == 'needs_attention'
    undo = project_tasks(project, scope_key='project', specialist_instance_id='smoke', operation='undo', operation_id=done['operation_id'])
    assert files.decide(project, 'project', undo['operation_id'], approve=True)['status'] == 'queued'
    restored = wait(project, undo['operation_id'])
    assert (root / source['expected_outputs'][0]).read_text() == '992'
    assert not {n['id']: n for n in load_plan_json(project)['nodes']}[source['action_id']]['deleted']
    print(json.dumps({'ok': True, 'fixture': project, 'merge': done['status'], 'undo': restored['status'],
                      'runtime_task_id': done['runtime_task_id'], 'real_project_untouched': True}))


if __name__ == '__main__':
    main()
