"""A saved edit is the current Plan; only Run authorizes computation."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import select
from test_mapcore_store import store
from test_mapcore_planning_adapters import live
from test_mapcore_task_commands import create, propose, SPECIALIST, HUMAN
from test_mapcore_execution import confirm, claim, start, control, checkpoint, finish, tool, OWNER, TOKEN
from test_task_unit_publication import new_unit, reviewed, publish, complete

from backend.services.mapcore import schema as db
from backend.services.mapcore.events import Actor
from backend.services.mapcore.execution_commands import ExecutionCommands
from backend.services.mapcore.store import MapCoreConflict, HiResTransaction


def work(title='Updated plan', operation='first_run'):
    return {'plan': {'title': title, 'operations': [operation],
                     'specialist_plan': ['Inspect inputs and produce the requested result'], 'inputs': []}}


def save(tasks, aid, request='edit', version=None, **kwargs):
    return tasks.save_plan(aid, actor=SPECIALIST,
        expected_version=version or tasks.current(aid)[1]['version'],
        proposal=kwargs.pop('proposal', work()), request_id=request, **kwargs)


def test_expected_outputs_persist_in_plan_without_becoming_actual_results(live):
    root, tasks = live
    task = create(tasks, inputs=[])
    proposed = work()
    proposed['plan']['expected_outputs'] = ['report.md', 'tables/summary.csv', 'plots/']
    save(tasks, task['action_id'], proposal=proposed)
    state, action = tasks.current(task['action_id'])
    assert state['plan']['expected_outputs'] == ['report.md', 'tables/summary.csv', 'plots']
    assert action['expected_outputs'] == [action['output_dir'] + '/' + path.rstrip('/') for path in proposed['plan']['expected_outputs']]
    assert action['status'] == 'awaiting_confirmation'
    assert action['execution_run_id'] is None
    assert not action['output_files']
    assert not (Path(root) / action['output_dir'] / 'report.md').exists()


def test_new_compact_plan_accepts_expected_folders_and_extensionless_files(live):
    root, tasks = live
    submitted = work()['plan']
    submitted['expected_outputs'] = ['plots/', 'tables', 'README', 'report.md']
    receipt = tasks.create(plan=submitted, actor=SPECIALIST, worker_id=1,
                           worker_type='analysis', request_id='new-folders')
    state, action = tasks.current(receipt['action_id'])
    assert state['plan']['expected_outputs'] == ['plots', 'tables', 'README', 'report.md']
    assert action['expected_outputs'] == [action['output_dir'] + '/' + path
                                         for path in state['plan']['expected_outputs']]
    assert not action['output_files'] and action['execution_run_id'] is None
    assert not (Path(root) / action['output_dir']).exists()


@pytest.mark.parametrize('path', ['../other', '/tmp/other', 'outputs/T999/report.md',
                                 'plots/*.pdf', '.work/', 'runs/003/', 'task_card.json'])
def test_new_compact_expected_outputs_keep_scope_and_control_paths_protected(live, path):
    _, tasks = live
    submitted = work()['plan']
    submitted['expected_outputs'] = [path]
    with pytest.raises(ValueError):
        tasks.create(plan=submitted, actor=SPECIALIST, worker_id=1,
                     worker_type='analysis', request_id='bad-output')
    assert tasks.store.list_entities('p1', entity_type='task')['items'] == []


def test_save_updates_plan_atomically_idempotently_without_review_or_run(live):
    root, tasks = live
    first = create(tasks, inputs=[])
    aid = first['action_id']
    old_preview = ExecutionCommands(tasks.store, 'p1').preview(aid)
    saved = save(tasks, aid, version=1)
    assert save(tasks, aid, version=1) == saved
    state, action = tasks.current(aid)
    assert saved['status'] == 'plan_saved' and saved['plan_updated']
    assert not saved['execution_started'] and saved['delivery_version'] == 1
    assert state['plan']['title'] == 'Updated plan'
    assert action['status'] == 'awaiting_confirmation' and action['execution_run_id'] is None
    assert tasks.read_proposal(aid, saved['planning_run_id'])[0]['status'] == 'applied'
    assert tasks.chat_context(aid)['pending_proposal'] is None
    with tasks.store.read_snapshot() as conn:
        assert not conn.execute(select(db.dispatches)).first()
    assert not list(Path(root).glob('outputs/**/*'))
    second = save(tasks, aid, 'edit again', proposal=work('A small adjustment'))
    assert second['delivery_version'] == 1
    with pytest.raises(MapCoreConflict):
        save(tasks, aid, version=1)  # stale receipt cannot undo newer content
    runtime = ExecutionCommands(tasks.store, 'p1')
    with pytest.raises(MapCoreConflict):
        runtime.confirm(aid, actor=HUMAN, expected_version=1,
                        approval_hash=old_preview['approval_hash'], request_id='stale-run')
    with pytest.raises(ValueError, match='human'):
        runtime.confirm(aid, actor=SPECIALIST, expected_version=second['version'],
                        approval_hash=runtime.preview(aid)['approval_hash'], request_id='model-run')
    run = confirm(runtime, second)
    contract = tasks.store.get_entity('p1', 'execution_contract', aid + ':' + run['execution_run_id'])['payload']
    assert contract['plan']['title'] == 'A small adjustment'


def test_completed_edit_creates_v2_once_and_preserves_results_and_history(live):
    root, tasks = live
    initial = new_unit(tasks)
    files, runtime, old_run, _, ids = reviewed(live, initial)
    publish(files, old_run['action_id'], old_run['execution_run_id'])
    complete(runtime, old_run, ids)
    aid = initial['action_id']
    old = tasks.current(aid)[1]
    artifact = tasks.store.get_entity('p1', 'artifact', ids[0])
    contract = tasks.store.get_entity('p1', 'execution_contract', aid + ':' + old_run['execution_run_id'])
    result_path = Path(root) / old['task_root_dir'] / 'report.md'
    before = result_path.read_bytes()
    saved = save(tasks, aid, proposal=work('Additional analysis', 'append'))
    assert saved['delivery_version'] == 2 and tasks.current(aid)[1]['last_completed']['execution_run_id'] == old_run['execution_run_id']
    again = save(tasks, aid, 'refine-v2', proposal=work('Refined additional analysis', 'append'))
    assert again['delivery_version'] == 2
    assert result_path.read_bytes() == before
    assert tasks.store.get_entity('p1', 'artifact', ids[0]) == artifact
    assert tasks.store.get_entity('p1', 'execution_contract', aid + ':' + old_run['execution_run_id']) == contract
    assert len(tasks.store.list_entities('p1', entity_type='execution_run')['items']) == 1


def test_competing_plan_saves_only_commit_once(live):
    _, tasks = live
    aid = create(tasks)['action_id']
    def edit(number):
        try:
            return save(tasks, aid, str(number), version=1, proposal=work(str(number)))
        except MapCoreConflict:
            return None
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, range(2)))
    assert len([r for r in results if r]) == 1
    assert len(tasks.store.list_entities('p1', entity_type='task_proposal')['items']) == 1


def test_failed_save_rolls_back_new_draft_and_keeps_previous_plan(live, monkeypatch):
    _, tasks = live
    aid = create(tasks)['action_id']
    legacy = propose(tasks, aid)
    before = tasks.current(aid)
    original = HiResTransaction._append_change
    def fail(self, event):
        if event['event_type'] == 'task.plan_updated':
            raise RuntimeError('injected save failure')
        return original(self, event)
    monkeypatch.setattr(HiResTransaction, '_append_change', fail)
    with pytest.raises(RuntimeError, match='injected'):
        save(tasks, aid)
    assert tasks.current(aid) == before
    assert tasks.read_proposal(aid, legacy['planning_run_id'])[0]['status'] == 'ready'
    assert len(tasks.store.list_entities('p1', entity_type='task_proposal')['items']) == 1


def paused_task(tasks):
    runtime = ExecutionCommands(tasks.store, 'p1')
    initial = create(tasks, inputs=[])
    receipt = confirm(runtime, initial)
    claim(runtime, receipt)
    start(runtime, receipt)
    tool(runtime, receipt, 'started')
    tool(runtime, receipt, 'completed', result='Observed inputs')
    checkpoint(runtime, receipt)
    pause = control(runtime, receipt, 'pause')
    runtime.acknowledge_pause(receipt['action_id'], receipt['execution_run_id'],
        owner=OWNER, token=TOKEN, pause_token=pause['pause_token'], request_id='ack-pause')
    return runtime, receipt


def test_paused_edit_waits_for_exit_keeps_checkpoint_and_does_not_start(live, monkeypatch):
    _, tasks = live
    runtime, receipt = paused_task(tasks)
    aid, rid = receipt['action_id'], receipt['execution_run_id']
    old_contract = tasks.store.get_entity('p1', 'execution_contract', aid + ':' + rid)
    def acknowledge_exit(_seconds):
        assert tasks.current(aid)[1]['status'] == 'stopping'
        assert tasks.current(aid)[0]['plan']['title'] == 'Inspect inputs'
        finish(runtime, receipt, outcome='interrupted')
    monkeypatch.setattr('time.sleep', acknowledge_exit)
    saved = save(tasks, aid, proposal=work('Add a figure', 'append'))
    action = tasks.current(aid)[1]
    assert saved['delivery_version'] == 1 and action['execution_run_id'] is None
    assert action['status'] == 'awaiting_confirmation' and not action['runtime_active']
    old = tasks.store.get_entity('p1', 'execution_run', aid + ':' + rid)['payload']
    assert old['status'] == 'interrupted' and old['checkpoint_ref']
    assert len(runtime.trace(aid, rid)['calls']) == 1
    assert tasks.store.get_entity('p1', 'execution_contract', aid + ':' + rid) == old_contract


def test_invalid_or_foreign_paused_edit_cannot_stop_run(live, monkeypatch):
    _, tasks = live
    runtime, receipt = paused_task(tasks)
    aid = receipt['action_id']
    def no_release(*args, **kwargs):
        pytest.fail('Rejected content must not stop Runtime')
    monkeypatch.setattr(ExecutionCommands, 'release_for_plan', no_release)
    with pytest.raises(ValueError):
        save(tasks, aid, proposal={'plan': {}})
    with pytest.raises(ValueError, match='assigned'):
        tasks.save_plan(aid, actor=Actor('specialist', 'someone-else'), expected_version=1,
                        proposal=work('Foreign', 'modify'), request_id='foreign')
    assert tasks.current(aid)[1]['status'] == 'paused'
    assert tasks.chat_context(aid)['pending_proposal'] is None


def test_resuming_during_plan_save_cannot_rewrite_or_stop_active_contract(live, monkeypatch):
    _, tasks = live
    runtime, receipt = paused_task(tasks)
    aid = receipt['action_id']
    before = tasks.current(aid)[0]['plan']
    original = ExecutionCommands.control
    def resume_before_release(self, *args, **kwargs):
        if kwargs.get('_plan_edit'):
            original(self, aid, receipt['execution_run_id'], actor=HUMAN, command='resume',
                     expected_control_version=1, request_id='concurrent-resume')
        return original(self, *args, **kwargs)
    monkeypatch.setattr(ExecutionCommands, 'control', resume_before_release)
    with pytest.raises(MapCoreConflict, match='no longer paused'):
        save(tasks, aid, proposal=work('New work', 'append'))
    assert tasks.current(aid)[1]['status'] == 'running'
    assert tasks.current(aid)[0]['plan'] == before
    assert tasks.store.list_entities('p1', entity_type='task_proposal')['items'] == []
