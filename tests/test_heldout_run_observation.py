import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('run_observation', Path(__file__).resolve().parents[1] / 'performance_TEST/heldout_20261113/run_observation.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_acceptance_block_is_not_a_timeout_or_success():
    row = {'status':'needs_attention', 'runtime_active':False, 'execution_status':'succeeded',
           'publication_status':'blocked', 'tool_call_count':14,
           'tool_calls':[{'status':'completed'}, {'status':'failed'}],
           'acceptance_check':{'status':'error', 'detail':'repair invalid'}}
    assert module.is_settled(row)
    result = module.observation(row, expired=True)
    assert result['status'] == 'needs_attention' and result['tool_call_count'] == 14
    assert result['tool_calls_observed'] == 2 and result['failed_tool_calls'] == 1
    assert result['error'] == 'repair invalid'


def test_real_timeout_keeps_trace_and_active_states_are_not_settled():
    for status in ['running','reviewing','queued','pausing','paused']:
        assert not module.is_settled({'status':status, 'runtime_active':False})
    assert not module.is_settled({'status':'needs_attention', 'runtime_active':True})
    assert not module.is_settled({'status':'needs_attention'})
    result = module.observation({'status':'running', 'tool_calls':[{'status':'completed'}]}, expired=True)
    assert result['status'] == 'timeout' and result['tool_call_count'] == 1


def test_final_snapshot_transition_wins_over_previous_running_poll():
    old = {'action_id':'a', 'status':'running', 'tool_call_count':1}
    latest = {'action_id':'a', 'status':'needs_attention', 'runtime_active':False, 'tool_call_count':14}
    snapshot = {'data':{'execution_session':{'actions':[{'action_id':'other'}, latest]}}}
    result = module.observation(module.latest_action(snapshot, 'a', old), expired=True)
    assert result['status'] == 'needs_attention' and result['tool_call_count'] == 14
    assert result['poll_budget_expired']


def test_null_count_does_not_hide_observed_calls_on_timeout():
    result = module.observation({'status':'running', 'tool_call_count':None,
                                 'tool_calls':[{'status':'completed'}]}, expired=True)
    assert result['status'] == 'timeout' and result['tool_call_count'] == 1
