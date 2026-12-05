"""Delete one update/run, never the whole task or another run's artifacts."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import uuid

from backend.services.files import task_bundle_service as bundles


def _has_run(action: dict) -> bool:
    # cancelled/completed_at alone is not evidence that a draft was executed.
    return bool(action.get('started_at') or action.get('dispatch_id') or action.get('tool_calls')
                or action.get('output_files') or action.get('actual_output_refs')
                or action.get('status') in {'running', 'reviewing', 'completed', 'failed', 'needs_attention'})


def _audit(project: str, action_id: str, receipt: dict, session: dict) -> None:
    from backend.services.observer.observer_engine import observer_engine
    observer_engine.record(
        event_type='task.bundle.run_deleted', project_id=observer_engine._project_id(project),
        project_path=project, source='task_bundle', subject_type='task', subject_id=action_id,
        payload=receipt, idempotency_key=f"task-run-deleted:{action_id}:{receipt['execution_run_id']}")
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    sessions._observe_session_safely('execution.session.action.run_deleted', project, session,
        reason=f"Deleted execution version {receipt['execution_run_id']}.")


def delete_run(project: str, action_id: str, run_id: str, *, expected_action_version: int,
               expected_plan_version: int, confirmation_token: str = '') -> dict:
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    from backend.services.files.file_change_service import assert_idle
    from backend.services.files.file_location_service import assert_bundle_not_reorganized

    with bundles.transaction(project), sessions._SESSION_ACTION_LOCK:
        state = bundles.read_task(project, action_id)
        if not state or state.get('deleted') or state.get('merged_into_action_id') or state.get('merged_sources'):
            raise ValueError('Task is missing, recycled or merged; manage the whole task instead')
        session = sessions.get_execution_session(project, state['session_id'])
        current = sessions.get_execution_action(project, state['session_id'], action_id)
        if not session or not current:
            raise ValueError('Execution session is missing')
        previous_deletion = (state.get('deleted_runs') or {}).get(run_id)
        if previous_deletion:
            _audit(project, action_id, previous_deletion, session)
            return {'deleted': True, 'already_deleted': True, 'execution_session': session,
                    'execution_run_id': run_id, 'recycle_path': previous_deletion['recycle_path']}
        if int(current['version']) != expected_action_version or int(state['plan_version']) != expected_plan_version:
            raise ValueError('Task changed; refresh before deleting this version')
        if current.get('status') in bundles.BUSY:
            raise ValueError('Stop the active execution before deleting a version')
        if state.get('file_error'):
            raise ValueError(state['file_error'])
        is_current = current.get('execution_run_id') == run_id
        target = current if is_current else bundles.history(project, action_id, run_id)
        if target.get('action_id') != action_id or int(target.get('attempt_no') or 1) <= 1:
            raise ValueError('This is the original execution, not an update; use Delete whole task')
        output_dir = str(target.get('output_dir') or '')
        source = bundles.safe_path(project, output_dir)
        root = bundles.safe_path(project, state['root_dir'])
        relative = source.relative_to(root)
        legacy_run = len(relative.parts) == 2 and relative.parts[0] == 'runs'
        edition_run = (len(relative.parts) == 4 and relative.parts[0] == 'revisions'
            and relative.parts[1].startswith('v') and relative.parts[1][1:].isdigit() and relative.parts[2] == 'runs')
        if not (legacy_run or edition_run) or not source.name.isdigit():
            raise ValueError('Only an isolated runs/NNN update directory can be deleted')
        if source.exists() and not source.is_dir():
            raise ValueError('Execution output path is not a directory')
        assert_bundle_not_reorganized(project, state['root_dir'])
        assert_idle(project, [output_dir])
        summaries = [r for r in state.get('runs') or [] if r.get('execution_run_id') != run_id]
        remaining = [r for r in summaries if not r.get('source_action_id') or r['source_action_id'] == action_id]
        restored = None
        if is_current:
            base_id = target.get('base_execution_run_id') or target.get('resume_from_execution_run_id')
            candidate = next((r for r in remaining if r['execution_run_id'] == base_id), None)
            if not candidate and remaining:
                candidate = max(remaining, key=lambda r: int(r.get('attempt_no') or 1))
            if not candidate:
                raise ValueError('No previous execution remains; delete the whole task instead')
            restored = bundles.history(project, action_id, candidate['execution_run_id'])
            if restored.get('status') not in {'completed', 'failed', 'needs_attention', 'cancelled'}:
                raise ValueError('Previous execution is not terminal')
            if not bundles.safe_path(project, restored['output_dir']).is_dir():
                raise ValueError('Previous execution folder is missing; restore its location first')

        references = []
        for other in bundles.states(project):
            if other.get('deleted') or other.get('merged_into_action_id'):
                continue
            records = list(other.get('runs') or [])
            live = sessions.get_execution_action(project, other['session_id'], other['action_id'])
            if live:
                records.append(live)
            for record in records:
                if other['action_id'] == action_id and record.get('execution_run_id') == run_id:
                    continue
                if any(ref.get('producer_action_id') == action_id and
                       (ref.get('producer_execution_run_id') == run_id or
                        str(ref.get('path') or '').startswith(output_dir + '/'))
                       for ref in record.get('input_refs') or []):
                    references.append(other.get('task_no') or other['action_id'])
        references = sorted(set(references))
        # User-added files in a never-run folder deserve the same warning as outputs.
        has_files = source.is_dir() and any(p.name not in {'run.json', 'contract.json', 'events.jsonl'} for p in source.iterdir())
        needs_confirmation = _has_run(target) or has_files or bool(references)
        token = hashlib.sha256(json.dumps([action_id, run_id, current['version'], state['plan_version'],
            state.get('plan_hash'), output_dir, references, source.stat().st_mtime_ns if source.exists() else None],
            sort_keys=True).encode()).hexdigest()
        if needs_confirmation and confirmation_token != token:
            return {'needs_confirmation': True, 'confirmation_token': token, 'execution_run_id': run_id,
                    'output_dir': output_dir, 'referenced_by': references,
                    'message': 'Deleting removes this version and its result folder. Tasks that reference it may need new inputs.'}

        before_state, before_session = deepcopy(state), deepcopy(session)
        old_card = bundles.read_json(root / 'task_card.json')
        recycle = bundles._store(project) / 'recycle' / action_id / uuid.uuid4().hex / 'run'
        recycle.parent.mkdir(parents=True, exist_ok=True)
        restored_task = None
        state['runs'] = summaries
        state['attempt_counter'] = max(int(state.get('attempt_counter') or 0), int(target.get('attempt_no') or 1),
                                       int(current.get('attempt_no') or 1))
        # Monotonic authorization revision, even when the displayed plan goes back.
        if restored:
            restored = {**restored, 'version': int(current['version']) + 1,
                        'task_root_dir': state['root_dir'], 'updated_at': bundles.now()}
            restored['action_hash'] = sessions._execution_action_plan_hash(restored)
            state.update(plan=bundles.plan_from(restored), plan_version=int(restored.get('plan_version') or
                candidate.get('plan_version') or candidate.get('version') or 1),
                latest_status=restored['status'], current_execution_run_id=restored['execution_run_id'],
                latest_execution_run_id=restored['execution_run_id'], current_output_dir=restored['output_dir'],
                planned_output_refs=deepcopy(restored.get('planned_output_refs') or []),
                restored_execution_run_id=restored['execution_run_id'])
            restored['plan_version'] = state['plan_version']
            state['plan_hash'] = bundles.plan_hash(state['plan'])
            state.pop('file_error', None)
            session = sessions._put_execution_action(session, restored, select=True)
            sessions._remove_execution_action_authorization(session, action_id)
            restored_task = {k: deepcopy(restored.get(k)) for k in ('title', 'instruction', 'summary', 'output_dir',
                'output_files', 'inputs', 'input_refs', 'dependencies', 'result_digest', 'execution_run_id')}
            restored_task['status'] = {'completed': 'succeeded', 'needs_attention': 'blocked'}.get(restored['status'], restored['status'])
        else:
            current['version'] = int(current['version']) + 1
            current['action_hash'] = sessions._execution_action_plan_hash(current)
            session = sessions._put_execution_action(session, current, select=False)
            if current.get('status') != 'awaiting_confirmation':
                state['restored_execution_run_id'] = current['execution_run_id']
        session = sessions._refresh_execution_session_rollup(session)
        session['updated_at'] = bundles.now()
        deletion = {'execution_run_id': run_id, 'output_dir': output_dir, 'attempt_no': target.get('attempt_no'),
                    'deleted_at': bundles.now(), 'recycle_path': recycle.relative_to(Path(project).resolve()).as_posix(),
                    'restored_task': restored_task, 'referenced_by': references}
        state['deleted_runs'] = {**state.get('deleted_runs', {}), run_id: deletion}
        # Keep server-owned contracts/receipts for audit, but hide them from live
        # history and the output index. The exact output directory is recoverable.
        bundles.write_json(recycle.parent / 'deleted_version.json', {'action': bundles._public_action(target),
            'previous_state': before_state, 'deletion': deletion})
        moved = False
        try:
            if source.exists():
                os.rename(source, recycle)
                moved = True
            bundles._save_state(project, state)
            if restored:
                bundles.write_json(root / 'task_card.json', bundles._card(state))
            sessions._write_json_atomic(sessions.execution_session_file_path(project, state['session_id']), session)
        except Exception:
            if moved:
                os.rename(recycle, source)
            bundles._save_state(project, before_state)
            bundles.write_json(root / 'task_card.json', old_card)
            sessions._write_json_atomic(sessions.execution_session_file_path(project, state['session_id']), before_session)
            raise
        _audit(project, action_id, deletion, session)
        return {'deleted': True, 'execution_session': session, 'execution_run_id': run_id,
                'recycle_path': deletion['recycle_path']}
