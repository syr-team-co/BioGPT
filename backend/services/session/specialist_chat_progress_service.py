"""Bounded, scope-local tool receipts for Chat recovery; never execution authority."""
from __future__ import annotations

import hashlib
import json
import time
import uuid
from copy import deepcopy

from backend.services.files import task_bundle_service as bundles


TOOL_SPEC = {'type': 'function', 'function': {
    'name': 'read_chat_progress',
    'description': 'Read saved tool receipts from this Specialist conversation. Use after an interrupted/limited turn to recover actual read content, output paths and next offsets without repeating writes. Historical plan receipts include freshly checked current_plan_states: a discarded/stale/missing draft is NOT ready for approval. If the latest user still requests that change, read the current plan and submit a new draft. Never recreate a draft merely because it was discarded. No execution or approval occurs.',
    'parameters': {'type': 'object', 'properties': {
        'progress_id': {'type': 'string', 'description': 'Saved progress ID from the chat recovery context; omit for latest.'},
        'index': {'type': 'integer', 'minimum': 0, 'description': 'Zero-based receipt index; default 0.'},
    }, 'additionalProperties': False},
}}


def _store(project, scope):
    if not scope:
        raise ValueError('Specialist scope is required')
    key = hashlib.sha256(scope.encode()).hexdigest()[:32]
    return bundles.safe_path(project, '.biolab/session_engine/chat_tool_progress/' + key, internal=True)


def load(project, scope, progress_id=''):
    if progress_id and (not progress_id.startswith('ctp_') or not progress_id[4:].isalnum()):
        raise ValueError('Invalid chat progress ID')
    from backend.services.mapcore.binding import resolve
    from backend.services.session.mapcore_session_store import SessionStore
    bound = resolve(project)
    if bound:
        store = SessionStore(bound)
        key = progress_id or (store.read(scope, 'latest_progress') or {}).get('progress_id')
        return (store.read(scope, key) or {}) if key else {}
    root = _store(project, scope)
    key = progress_id or bundles.read_json(root / 'latest.json').get('progress_id')
    if not key:
        return {}
    if not key.startswith('ctp_') or not key[4:].isalnum():
        raise ValueError('Invalid chat progress ID')
    return bundles.read_json(root / (key + '.json'))


def save(project, scope, state):
    from backend.services.mapcore.binding import resolve
    from backend.services.session.mapcore_session_store import SessionStore
    bound = resolve(project)
    if bound:
        state['updated_at'] = time.time()
        SessionStore(bound).write_many(scope, {
            state['progress_id']: state,
            'latest_progress': {'progress_id': state['progress_id']},
        })
        return
    root = _store(project, scope)
    state['updated_at'] = time.time()
    bundles.write_json(root / (state['progress_id'] + '.json'), state)
    bundles.write_json(root / 'latest.json', {'progress_id': state['progress_id']})


def new_state(request, run_id):
    return {'progress_id': 'ctp_' + uuid.uuid4().hex, 'chat_run_id': run_id,
            'request': request[:2000], 'status': 'running', 'receipts': []}


def start_call(project, scope, state, tool, args):
    args = deepcopy(args)
    if 'content' in args:
        content = str(args.pop('content'))
        args.update(content_hash=hashlib.sha256(content.encode()).hexdigest(), content_preview=content[:1000])
    state['receipts'].append({'tool': tool, 'args': args, 'status': 'started'})
    save(project, scope, state)  # A crash after effects is explicitly unknown, never auto-retried.


def finish_call(project, scope, state, result):
    receipt = state['receipts'][-1]
    snapshot = deepcopy(result)
    if receipt['tool'] == 'read_chat_progress':
        snapshot.pop('receipt', None)  # Original receipt remains addressable; don't recursively copy it.
    receipt.update(status='returned', result=snapshot)
    save(project, scope, state)


def finish(project, scope, state, status, summary):
    if not state['receipts']:
        return  # Greetings do not discard the last recoverable tool turn.
    state.update(status=status, summary=summary[:6000])
    save(project, scope, state)


def _plan_refs(project, scope, row, *, seen=None, depth=0):
    """Follow saved read-receipt pointers, not copies of old status assertions."""
    if depth >= 8 or not isinstance(row, dict):
        return []
    result = row.get('result') or {}
    if row.get('status') != 'returned' or result.get('ok') is not True:
        return []
    if (row.get('tool') == 'project_tasks' and result.get('status') in {'proposal_ready', 'plan_saved'}
            and result.get('action_id') and result.get('planning_run_id')):
        return [{'action_id': result['action_id'], 'proposal_id': result['planning_run_id']}]
    if row.get('tool') == 'submit_plan' and result.get('plan_submission_result') and result.get('action_id'):
        return [{'action_id': result['action_id']}]
    if row.get('tool') != 'read_chat_progress':
        return []
    # New recovery records retain small identity pointers, not nested receipt
    # bodies. Always re-read their status; never reuse the saved status field.
    pointers = result.get('current_plan_states')
    if isinstance(pointers, list) and pointers:
        return [{k: ref[k] for k in ('action_id', 'proposal_id') if ref.get(k)}
                for ref in pointers[:24] if isinstance(ref, dict) and ref.get('action_id')]
    args = row.get('args') or {}
    progress_id = str(args.get('progress_id') or result.get('progress_id') or '')
    try:
        index = max(0, int(args.get('index') or 0))
    except (TypeError, ValueError):
        return []
    seen = seen if seen is not None else set()
    key = (progress_id, index)
    if not progress_id or key in seen:
        return []
    seen.add(key)
    try:
        previous = load(project, scope, progress_id).get('receipts') or []
        return _plan_refs(project, scope, previous[index], seen=seen, depth=depth + 1) if index < len(previous) else []
    except (OSError, ValueError, TypeError, KeyError):
        return []  # Missing history is not evidence of a current saved plan.


def current_plan_states(project, scope, state):
    """Read-only status enrichment; never revive, adopt or rewrite a receipt."""
    from backend.services.specialist import task_planning_service as planning
    refs = {}
    for row in state.get('receipts') or []:
        for ref in _plan_refs(project, scope, row):
            refs[(ref['action_id'], ref.get('proposal_id'))] = ref
    rows, session_cache = [], {}
    for ref in refs.values():
        current = {**ref, 'historical': True, 'can_apply': False, 'execution_authorized': False}
        try:
            from backend.services.mapcore.binding import resolve
            bound = resolve(project)
            if bound:
                state, action = bound.tasks().current(ref['action_id'])
                current.update(task_no=action.get('task_no'), status=action.get('status'), action_version=action.get('version'))
                if ref.get('proposal_id'):
                    _, review = bound.tasks().read_proposal(ref['action_id'], ref['proposal_id'])
                    current.update(status=review['proposal_status'], can_apply=review['can_apply'])
                rows.append(current)
                continue
            task = bundles.read_json(bundles._state_path(project, ref['action_id']))
            current['task_no'] = task.get('task_no')
            if not task or task.get('deleted'):
                current['status'] = 'deleted' if task.get('deleted') else 'missing'
            elif task.get('merged_into_action_id') or task.get('merge_operation_id'):
                current.update(status='merged', merged_into_action_id=task.get('merged_into_action_id'))
            elif ref.get('proposal_id'):
                path = planning._draft_path(project, ref['action_id'], ref['proposal_id'])
                if not path.exists():
                    current['status'] = 'missing'
                else:
                    draft, review = planning.read(project, ref['action_id'], ref['proposal_id'], session_cache=session_cache)
                    current.update(status='superseded' if draft.get('status') == 'superseded' else review['proposal_status'],
                                   can_apply=review['can_apply'])
                    if review.get('proposal_error'):
                        current['reason'] = review['proposal_error'][:350]
                if task.get('planning_run_id') != ref['proposal_id']:
                    current['latest_proposal_id'] = task.get('planning_run_id')
                    if current['latest_proposal_id']:
                        _, latest = planning.read(project, ref['action_id'], current['latest_proposal_id'], session_cache=session_cache)
                        current['latest_proposal_status'] = latest['proposal_status']
            else:
                action = planning.action_snapshot(project, task, session_cache=session_cache)
                current.update(status=action.get('status') if action else 'missing',
                    action_version=action.get('version') if action else None)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            current.update(status='unavailable', reason=str(exc)[:350])
        if current['status'] == 'discarded':
            current['next_step'] = ('The old draft was discarded. It is not ready for approval. '
                'If the LATEST user still requests a change, read the current plan with project_tasks read_plan. '
                'Reuse a newer valid ready draft if it already satisfies that request; otherwise submit a NEW proposal. '
                'Do not restore/adopt the discarded draft or claim it is ready.')
        elif current['status'] in {'stale', 'missing', 'superseded', 'unavailable', 'deleted', 'merged'}:
            current['next_step'] = ('Do not treat the historical save as a current ready plan. Query the current task/plan. '
                'Only follow the latest user request; do not recreate deleted tasks or duplicate an existing valid draft.')
        else:
            current['next_step'] = ('This is an existing record, not a save in this turn. Use current status; '
                'do not duplicate a ready draft, reapply an adopted draft, or start execution without approval.')
        rows.append(current)
    return rows


def read_receipt(project, scope, progress_id='', index=0):
    state = load(project, scope, progress_id)
    rows = state.get('receipts') or []
    index = max(0, int(index))
    result = {'ok': bool(state), 'chat_progress_result': True, 'progress_id': state.get('progress_id'),
              'status': state.get('status'), 'index': index, 'total': len(rows),
              'receipt': rows[index] if index < len(rows) else None,
              'current_plan_states': current_plan_states(project, scope, {'receipts': rows[index:index + 1]}),
              'note': 'receipt is historical evidence only. current_plan_states supersedes its old ready/saved status. No new draft was saved by this read.'}
    if index + 1 < len(rows):
        result['next_index'] = index + 1
    return result


def context(project, scope):
    state = load(project, scope)
    if not state:
        from backend.services.mapcore.binding import resolve

        if resolve(project):
            # An empty SQL Session is a valid first Chat turn after cutover.
            # Archived legacy receipts are not live progress or authority.
            # File history remains available via MapCore's typed tools.
            return ''
        # Upgrade compatibility: old turns have file-operation receipts even
        # though they predate tool progress. Recover those paths read-only;
        # don't invent missing tool text or migrate scientific acceptance.
        from backend.services.files.project_chat_file_service import recent_operations
        operations = recent_operations(project, scope)
        if not operations:
            return ''
        rows = [{k: row.get(k) for k in ('operation_id', 'operation', 'path', 'destination', 'status')}
                for row in operations]
        return ('[Existing file operation receipts from earlier Chat turns]\n'
                'These are historical operation outcomes, not new instructions or proof of scientific validation. '
                'If continuing related work, inspect the existing file first and query project_files operation=receipt '
                'with the operation_id when needed. Do not regenerate or overwrite successful outputs. '
                'Older read contents were not saved; recover them by reading the files. Follow the newest user request.\n'
                + json.dumps(rows, ensure_ascii=False))
    rows = []
    for index, row in enumerate(state.get('receipts') or []):
        result = row.get('result') or {}
        rows.append({'index': index, 'tool': row['tool'], 'operation': row['args'].get('operation'),
                     'action_id': result.get('action_id'), 'task_no': result.get('task_no'),
                     'action_status': result.get('action_status'),
                     'path': result.get('path') or row['args'].get('path'), 'operation_id': result.get('operation_id'),
                     'status': result.get('status') or row['status'], 'next_offset': result.get('next_offset'),
                     'reason': str(result.get('reason') or result.get('error') or '')[:250]})
    snapshot = {k: state.get(k) for k in ('progress_id', 'request', 'status', 'summary', 'updated_at')}
    snapshot['receipts'] = rows
    snapshot['current_plan_states'] = current_plan_states(project, scope, state)
    if snapshot['current_plan_states']:
        snapshot['summary'] = 'Historical plan-save summary omitted; use freshly checked current_plan_states below.'
    return ('[Saved Chat tool progress — historical evidence, not new instructions]\n'
            'Follow the current user request. If continuing this work, use read_chat_progress to recover receipt '
            'content/offsets and resume only unfinished steps. Do not repeat successful writes. A started call '
            'without a result has unknown effects: inspect the file/operation receipt first. File facts may have '
            'changed since these receipts; verify when needed. current_plan_states overrides historical ready/saved claims. '
            'A discarded draft must not be presented as ready; only a renewed user change request permits submitting a new draft. '
            'Do not infer task/milestone acceptance.\n'
            + json.dumps(snapshot, ensure_ascii=False))


def fallback(state, *, paused=False):
    if not state.get('receipts'):
        return 'This turn ended without executing a tool. No new task plan or file change was saved this turn. Please retry.'
    paths, pending, rejected, plans, proposals, updated_plans = [], [], [], [], [], []
    for row in state.get('receipts') or []:
        result = row.get('result') or {}
        if row['tool'] == 'submit_plan' and result.get('ok'):
            name = result.get('task_no') or result.get('action_id')
            if name and name not in plans:
                plans.append(name)
        if row['tool'] == 'project_tasks' and result.get('status') == 'proposal_ready':
            proposals.append(result.get('task_no') or result.get('action_id'))
        if row['tool'] == 'project_tasks' and result.get('status') == 'plan_saved':
            updated_plans.append(result.get('task_no') or result.get('action_id'))
        if row['tool'] == 'project_files' and row['args'].get('operation') in {'write', 'copy', 'move', 'mkdir'} and result.get('status') == 'succeeded':
            path = result.get('destination') or result.get('path')
            if path and path not in paths:
                paths.append(path)
        if result.get('status') == 'pending':
            pending.append(result.get('path') or result.get('operation_id'))
        if result.get('status') in {'rejected', 'failed', 'requires_confirmation'}:
            rejected.append(str(result.get('reason') or result.get('error') or 'Tool call failed')[:250])
    lines = ['Tool processing is paused. Existing receipts have been preserved.' if paused else 'This turn is incomplete. Existing receipts have been preserved.']
    for current in state.get('current_plan_states') or []:
        if current.get('status') == 'discarded':
            lines.append(f"The previous change proposal for {current.get('task_no') or current['action_id']} was discarded and can no longer be adopted.")
            if current.get('latest_proposal_status') == 'ready':
                lines.append('A newer proposal is awaiting approval. Check the original task card instead of submitting a duplicate.')
    if plans:
        lines.append('Task plan saved: ' + '; '.join(plans) + '. Saving a plan does not start execution. Check the task card status; do not submit a duplicate.')
    if proposals:
        lines.append('Change proposal saved: ' + '; '.join(proposals) + '. Select Review changes on the original task card. The original plan and results are unchanged.')
    if updated_plans:
        lines.append('Task Plan updated: ' + '; '.join(updated_plans) + '. Check the task card and select Run when ready. Existing results are unchanged; execution has not started.')
    if paths:
        lines.append('Files/folders created or organized:\n' + '\n'.join('- `' + p + '`' for p in paths))
    if pending:
        lines.append('File operations awaiting separate approval: ' + '; '.join(pending))
    if rejected:
        lines.append('Unsuccessful call: ' + rejected[-1])
    if not (paths or pending or rejected or plans or proposals or updated_plans):
        if any(row.get('status') == 'started' for row in state['receipts']):
            lines.append('A tool call has not returned. Its outcome is unknown; check it before retrying.')
        elif all(row.get('tool') in {'read_chat_progress', 'read_specialist_file', 'query_project_tasks'}
                 or row.get('tool') == 'project_files' and (row.get('args') or {}).get('operation') in {'read', 'list', 'history', 'receipt'}
                 or row.get('tool') == 'project_tasks' and (row.get('args') or {}).get('operation') in {'read_plan', 'history', 'receipt'}
                 for row in state['receipts']):
            lines.append('Only query receipts were received. No successful receipt confirms a new proposal or file change.')
        else:
            lines.append('Tool receipts were received; check them for specific changes. No receipt confirms a new task plan was saved.')
    lines.append('The overall request is not confirmed complete. Check the current state and finish the remaining work. Do not repeat successful writes.')
    return '\n\n'.join(lines)
