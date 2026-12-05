import json

import pytest

from backend.services.files import task_bundle_service as bundles
from backend.services.files.task_continuation_service import resume_progress, RESUME_INSTRUCTIONS


def run(run_id, *, intent='revise', base='', calls=None):
    return dict(action_id='a1', execution_run_id=run_id, output_dir=f'outputs/T001/runs/{run_id}',
                execution_intent=intent, base_execution_run_id=base, tool_calls=calls or [],
                expected_outputs=[f'outputs/T001/runs/{run_id}/plots/result.pdf'],
                output_files=[f'outputs/T001/runs/{run_id}/manifest.json'], status='failed')


def call(sequence, **extra):
    return dict(call_id=f'c{sequence}', sequence=sequence, tool='run_shell', status='completed', exit_code=0,
                decision_summary=f'operation {sequence}', args={'command': f'command {sequence}'}, result=f'result {sequence}', **extra)


def test_resume_progress_preserves_early_work_and_distinguishes_budget_from_compute_failure(tmp_path):
    previous = run('r1', calls=[call(i) for i in range(1, 17)])
    previous['summary'] = 'Tool loop failed: 已达到本轮最大步数，请继续指示下一步。'
    artifact = tmp_path / previous['expected_outputs'][0]
    artifact.parent.mkdir(parents=True)
    artifact.write_bytes(b'pdf content')
    metadata = tmp_path / previous['output_files'][0]
    metadata.write_text('{}')
    before = artifact.read_bytes()
    action = {**run('r2', intent='resume', base='r1'), 'completion_criteria': ['Readable figure, inspect colors']}
    pack = resume_progress(str(tmp_path), action, previous)
    assert pack['stop_reason'] == 'step_limit'
    assert pack['tool_count'] == pack['successful_tool_count'] == 16
    assert pack['tool_ledger'][0]['call_id'] == 'c1'  # Not just the old last-six-call handoff.
    assert pack['last_recorded_tool']['call_id'] == 'c16'
    assert pack['recent_tool_results'][-1]['result_excerpt'] == 'result 16'
    assert pack['outputs'][0]['exists'] is True
    assert pack['outputs'][1]['platform_metadata'] is True
    assert 'Not automatically verified' in pack['criteria_status']
    assert artifact.read_bytes() == before
    assert not (tmp_path / action['output_dir']).exists(), 'Recovery projection never copies/writes results'
    assert 'do NOT execute the whole' in RESUME_INSTRUCTIONS


def test_chain_stops_at_revision_and_does_not_reuse_old_edition(monkeypatch, tmp_path):
    first = run('r1', base='old_edition', calls=[call(1)])
    previous = run('r2', intent='resume', base='r1', calls=[call(2)])
    seen = []
    def read(project, action, run_id):
        seen.append(run_id)
        assert action == 'a1' and run_id == 'r1'
        return first
    monkeypatch.setattr(bundles, 'history', read)
    pack = resume_progress(str(tmp_path), run('r3', intent='resume', base='r2'), previous)
    assert seen == ['r1']
    assert [row['execution_run_id'] for row in pack['source_receipts']] == ['r1', 'r2']
    assert pack['tool_count'] == 2


@pytest.mark.parametrize('reason', ['model_request_failed', 'step_limit', 'stopped'])
def test_machine_termination_reason_is_retained(reason, tmp_path):
    previous = run('r1', calls=[{**call(1), 'status': 'running', 'exit_code': None}])
    previous['result_digest'] = {'termination_reason': reason}
    pack = resume_progress(str(tmp_path), run('r2'), previous)
    assert pack['stop_reason'] == reason
    assert pack['successful_tool_count'] == 0
    assert pack['last_recorded_tool']['status'] == 'running'
    assert pack['outputs'][0]['exists'] is False


def test_large_receipts_are_bounded_valid_json_and_latest_failure_is_not_lost(tmp_path):
    previous = run('r1', calls=[{**call(i), 'args': {'command': 'x' * 100000}, 'result': 'y' * 100000,
                               'decision_summary': 'z' * 100000} for i in range(100)])
    previous['tool_calls'][-1].update(status='failed', exit_code=1, result='Missing PDF validator')
    pack = resume_progress(str(tmp_path), run('r2'), previous)
    serialized = json.dumps(pack, ensure_ascii=False)
    assert len(serialized) < 24500
    assert json.loads(serialized)['last_recorded_tool']['result_excerpt'] == 'Missing PDF validator'
    assert pack['tool_ledger_omitted'] > 0


def test_missing_or_cyclic_history_is_not_silently_treated_as_complete(monkeypatch, tmp_path):
    previous = run('r1', intent='resume', base='r1')
    monkeypatch.setattr(bundles, 'history', lambda *a: previous)
    assert resume_progress(str(tmp_path), run('r2'), previous)['warnings']
    def missing(*args):
        raise ValueError('deleted')
    monkeypatch.setattr(bundles, 'history', missing)
    assert 'unavailable' in resume_progress(str(tmp_path), run('r2'), previous)['warnings'][0]


def test_unsafe_paths_not_scanned(tmp_path):
    previous = run('r1')
    previous['expected_outputs'] = ['../outside', '/etc/passwd']
    pack = resume_progress(str(tmp_path), run('r2'), previous)
    assert all(row['exists'] is None for row in pack['outputs'][:2])
