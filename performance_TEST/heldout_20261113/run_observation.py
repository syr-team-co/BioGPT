"""Pure status observation: waiting for user intervention is not model execution.

No status here authorizes publication or counts a staged answer as delivered.
"""


def is_settled(action):
    if not isinstance(action, dict):
        return False
    status = action.get('status')
    if status in {'completed', 'failed', 'cancelled', 'error'}:
        return True
    return status in {'needs_attention', 'interrupted', 'blocked'} and action.get('runtime_active') is False


def observation(action, *, expired=False):
    action = action or {}
    calls = action.get('tool_calls') or []
    check = action.get('acceptance_check') or {}
    count = action.get('tool_call_count')
    if type(count) is not int or count < 0:
        count = len(calls)
    return {
        'status': action.get('status') if is_settled(action) else ('timeout' if expired else action.get('status', 'unknown')),
        'observed_status': action.get('status'),
        'execution_status': action.get('execution_status'),
        'runtime_active': action.get('runtime_active'),
        'publication_status': action.get('publication_status'),
        'acceptance_check': check,
        'tool_call_count': count,
        'failed_tool_calls': sum(c.get('status') == 'failed' for c in calls),
        'tool_calls_observed': len(calls),
        'output_dir': action.get('output_dir'),
        'working_output_dir': action.get('working_output_dir'),
        'error': action.get('error') or action.get('publication_error') or check.get('detail'),
        'execution_finished_at': action.get('finished_at'),
        'last_updated_at': action.get('updated_at'),
        'poll_budget_expired': expired,
    }


def latest_action(snapshot, action_id, fallback=None):
    actions = (snapshot.get('data') or {}).get('execution_session', {}).get('actions') or []
    return next((row for row in actions if row.get('action_id') == action_id), fallback)
