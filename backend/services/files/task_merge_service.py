"""Two task identities -> one current task, without rewriting either run's evidence.

Uses the existing durable file-change journal. Metadata commit is replayable under
the project lock; incomplete operations retain their locks until resumed/undone.
"""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import time
import uuid

from backend.services.files import task_bundle_service as bundles
from backend.services.files import file_change_service as changes
from backend.services.files import file_location_service as locations

TERMINAL = {'completed', 'failed', 'needs_attention', 'cancelled'}


def _files():
    return changes._files()


def _sessions():
    from backend.services.biolab.worker import worker_execution_session_service
    return worker_execution_session_service


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _action(project, state):
    return _sessions().get_execution_action(project, state['session_id'], state['action_id']) or {}


def _snapshot(project, identity, version):
    state = bundles.read_task(project, bundles._key(identity))
    if not state or state.get('deleted') or state.get('merged_into_action_id') or state.get('merge_operation_id'):
        raise ValueError('Task is missing, recycled, already merged or being reorganized')
    if state.get('file_error'):
        raise ValueError(state['file_error'])
    action = _action(project, state)
    if action.get('status') not in TERMINAL:
        raise ValueError('Only stopped/finished tasks can merge; stop running work and resolve unconfirmed plans first')
    if int(action.get('version') or 0) != int(version or 0):
        raise ValueError('Task version changed; query exact IDs and versions again')
    if not state['root_dir'].startswith('outputs/'):
        raise ValueError('Task merge currently requires folders under project outputs')
    if state.get('merged_sources'):
        raise ValueError('This task already contains merged history; undo its previous merge before regrouping')
    if state.get('plan_hash') != bundles.plan_hash(action):
        raise ValueError('Resolve the unsaved/unconfirmed task draft before merging')
    return {'state': deepcopy(state), 'action': deepcopy(action), 'action_hash': _digest(action)}


def _inventory(project, root):
    found, directories = [], []
    source = bundles.safe_path(project, root)
    if not source.is_dir():
        raise ValueError('Task folder is missing')
    for directory, dirs, names in os.walk(source, followlinks=False):
        directories.append(Path(directory).relative_to(Path(project)).as_posix())
        for name in [*dirs, *names]:
            path = Path(directory) / name
            if path.is_symlink():
                raise ValueError('Symbolic links are not supported in task merge')
        for name in names:
            path = Path(directory) / name
            if not path.is_file():
                raise ValueError('Task folders must contain ordinary files')
            found.append(path)
            if len(found) > changes.MAX_ENTRIES:
                raise ValueError('Select at most 10000 files per merge')
    return sorted(found), sorted(directories)


def propose(project, *, scope_key, specialist_instance_id, target_action_id, source_action_id,
            expected_target_version, expected_source_version, reason, chat_run_id=''):
    if not reason or not str(reason).strip():
        raise ValueError('Explain the user-requested continuation merge')
    if target_action_id == source_action_id:
        raise ValueError('Choose two different tasks')
    with bundles.transaction(project):
        target = _snapshot(project, target_action_id, expected_target_version)
        source = _snapshot(project, source_action_id, expected_source_version)
        old, new = source['state']['root_dir'], target['state']['root_dir']
        if changes._overlap(old, new):
            raise ValueError('Task roots must not overlap')
        changes.assert_idle(project, [old, new])
        for state in bundles.states(project):
            if state['action_id'] in {target_action_id, source_action_id} or state.get('deleted') or state.get('merged_into_action_id'):
                continue
            if any(changes._overlap(state['root_dir'], root) for root in (old, new)):
                raise ValueError('Another registered task overlaps these folders')
        # A partly reorganized source could otherwise leave half its outputs elsewhere.
        for ref in locations.records(project).values():
            if ref.get('producer_action_id') == source_action_id and ref.get('availability') != 'trashed' and not ref['path'].startswith(old + '/'):
                raise ValueError('Source results were already moved outside its folder; restore those changes before merging the task')
        files, directories = _inventory(project, old)
        root = Path(project)
        refs = bundles.artifact_refs(project)
        items, used, conflicts = [], set(), []
        history_root = f'{new}/history/{source_action_id}'
        if bundles.safe_path(project, history_root).exists():
            raise ValueError('History destination already exists')
        for path in files:
            relative = path.relative_to(root / old)
            control = path.name in _files().CONTROL_NAMES or any(p.startswith('.') for p in relative.parts)
            dest = root / (history_root if control else new) / relative
            if path.name == 'task_card.json':
                dest = dest.with_name('task_card.snapshot.json')
            original, counter = dest, 1
            while dest.exists() or str(dest) in used:
                dest = original.with_name(f'{original.stem}__from_{source["state"]["task_no"]}_{counter}{original.suffix}')
                counter += 1
            if dest != original:
                conflicts.append({'source': path.relative_to(root).as_posix(), 'kept_as': dest.relative_to(root).as_posix()})
            for parent in dest.parents:
                if parent == root:
                    break
                if parent.exists() and not parent.is_dir():
                    raise ValueError('Destination directory conflicts with an existing file')
            used.add(str(dest))
            item = {'source': path.relative_to(root).as_posix(), 'destination': dest.relative_to(root).as_posix(),
                    'stamp': changes._stamp(path), 'control_file': control}
            if not control:
                item['identity'] = locations.identify(project, item['source'], refs=refs)
            items.append(item)
        if not items:
            raise ValueError('Source task folder is empty')
        affected = []
        from backend.services.biolab.project_task_context_service import _catalog
        for task in _catalog(project):
            state = bundles.read_task(project, task['action_id'], refresh=False)
            action = _action(project, state) if state else {}
            if task['action_id'] not in {target_action_id, source_action_id} and any(
                str(p).removeprefix('/workspace/project_data/').startswith(old + '/') or str(p).removeprefix('/workspace/project_data/') == old
                for p in action.get('inputs') or []):
                affected.append({'action_id': task['action_id'], 'task_no': task.get('task_no')})
        row = {'operation_id': 'pfo_' + uuid.uuid4().hex, 'operation': 'merge_tasks', 'managed_change': True,
               'scope_key': scope_key, 'specialist_instance_id': specialist_instance_id, 'chat_run_id': chat_run_id,
               'path': old, 'destination': new, 'status': 'pending', 'created_at': time.time(), 'expires_at': time.time() + 900,
               'items': items, 'skipped': [], 'progress': {'completed': 0, 'total': len(items), 'bytes': sum(i['stamp']['bytes'] for i in items)},
               'task_merge': {'target': target, 'source': source, 'reason': str(reason)[:2000],
                              'source_directories': directories, 'history_root': history_root},
               'merge_preview': {'target_action_id': target_action_id, 'source_action_id': source_action_id,
                                 'target_task_no': target['state']['task_no'], 'source_task_no': source['state']['task_no'],
                                 'reason': str(reason)[:2000], 'conflict_count': len(conflicts), 'conflicts': conflicts[:20],
                                 'affected_tasks': affected[:30], 'affected_task_count': len(affected),
                                 'review_status': 'needs_review', 'warning': 'Historical run states and human acceptance are not changed. Embedded paths in documents/scripts/binary objects are not rewritten; inspect them after merge. Conflicting files are kept separately.'}}
        row['plan_hash'] = changes._plan_hash(row)
        if len(json.dumps(row).encode()) + 2 * len(json.dumps(row['task_merge']).encode()) > 14 * 1024 * 1024:
            raise ValueError('Task history is too large for one merge journal; no files were moved')
        _files()._save(project, row)
        _files()._audit(project, row, 'pending')
        return {'ok': False, 'project_file_result': True, **_files()._public(row)}


def validate(project, row):
    """Run before approval/resume/commit; concurrent edits invalidate the plan."""
    meta = row['task_merge']
    previous = _files().operation_receipt(project, 'project', row['undo_of']) if row.get('undo_of') else row
    for role in ('source', 'target'):
        snapshot = meta[role]
        state = bundles.read_task(project, snapshot['state']['action_id'], refresh=False)
        action = _action(project, state)
        expected = (previous.get('merge_after') or {}).get(role) if row.get('undo_of') else None
        # Retry a partially committed metadata transaction without writing over unrelated changes.
        expected = expected or (row.get('merge_after') or {}).get(role)
        allowed = {snapshot['action_hash']}
        if expected:
            allowed.add(expected['action_hash'])
        if _digest(action) not in allowed:
            raise ValueError('Task changed since merge preview; cannot overwrite newer task work')
        if state.get('plan_hash') != snapshot['state'].get('plan_hash'):
            raise ValueError('Task draft changed after preview')
        card = bundles.safe_path(project, state['root_dir']) / 'task_card.json'
        if card.exists() and bundles.plan_hash(bundles.read_json(card)) != snapshot['state'].get('plan_hash'):
            raise ValueError('Task file changed after preview')
    if not row.get('undo_of'):
        present, _ = _inventory(project, row['path']) if (Path(project) / row['path']).exists() else ([], [])
        planned = {i['source'] for i in row['items']}
        if any(p.relative_to(Path(project)).as_posix() not in planned for p in present):
            raise ValueError('New source files appeared after preview; merge cannot silently omit them')


def lock_tasks(project, row):
    for role in ('source', 'target'):
        state = bundles.read_task(project, row['task_merge'][role]['state']['action_id'], refresh=False)
        state['merge_operation_id'] = row['operation_id']
        bundles._save_state(project, state)


def _write_action(project, state, action):
    sessions = _sessions()
    session = sessions.get_execution_session(project, state['session_id'])
    session = sessions._put_execution_action(session, deepcopy(action), select=False)
    sessions._write_json_atomic(sessions.execution_session_file_path(project, state['session_id']), session)


def finalize(project, row):
    with bundles.transaction(project):
        validate(project, row)
        meta = row['task_merge']
        if row.get('undo_of'):
            after = {role: deepcopy(meta[role]) for role in ('target', 'source')}
        else:
            after = {role: deepcopy(meta[role]) for role in ('target', 'source')}
            target, source = after['target'], after['source']
            main = target['state']['action_id']
            source['state'].update(merged_into_action_id=main, merge_receipt=row['operation_id'])
            source['action'].update(merged_into_action_id=main, merge_receipt=row['operation_id'])
            descriptor = {'action_id': source['state']['action_id'], 'task_no': source['state']['task_no'],
                          'session_id': source['state']['session_id'], 'root_dir': row['path'],
                          'operation_id': row['operation_id']}
            for obj in (target['state'], target['action']):
                obj.update(merged_sources=[descriptor], merge_review_status='needs_review', merge_receipt=row['operation_id'])
            target['state']['merged_base_execution_run_id'] = target['action'].get('execution_run_id')
            # Keep producer IDs on individual artifacts; membership is not authorship.
            target['action']['output_files'] = list(dict.fromkeys([
                *(target['action'].get('output_files') or []),
                *(i['destination'] for i in row['items'] if not i.get('control_file'))]))
            target['action']['version'] = int(target['action'].get('version') or 1) + 1
            source['action']['version'] = int(source['action'].get('version') or 1) + 1
            for item in after.values():
                item['action_hash'] = _digest(item['action'])
        row['merge_after'] = after
        _files()._save(project, row)  # write-ahead metadata values for crash recovery
        for value in after.values():
            state = value['state']
            _write_action(project, state, value['action'])
            bundles._save_state(project, state)
        main_state = after['target']['state']
        bundles.write_json(bundles.safe_path(project, main_state['root_dir']) / 'task_card.json', bundles._card(main_state))
        if not row.get('undo_of'):
            history = bundles.safe_path(project, meta['history_root'])
            bundles.write_json(history / 'merge_receipt.json', {'operation_id': row['operation_id'], **row['merge_preview']})
            bundles.write_json(history / 'original_task_state.json', meta['source']['state'])
            for directory in sorted(meta['source_directories'], key=lambda p: len(p), reverse=True):
                path = bundles.safe_path(project, directory, internal=True)
                if path.exists():
                    path.rmdir()  # Fail closed if an external writer added a file.
        else:
            history = bundles.safe_path(project, meta['history_root'])
            for name in ('merge_receipt.json', 'original_task_state.json'):
                (history / name).unlink(missing_ok=True)
            for directory in meta['source_directories']:
                bundles.safe_path(project, directory, internal=True).mkdir(parents=True, exist_ok=True)
        publish(project, [v['state']['action_id'] for v in after.values()])
        bundles._event(project, meta['target']['state']['action_id'], 'merge_undone' if row.get('undo_of') else 'merged',
                       {'operation_id': row['operation_id'], **row['merge_preview']})


def publish(project, identities):
    from backend.routes.worker_routes import _project_execution_action_to_plan
    for identity in identities:
        state = bundles.read_task(project, identity, refresh=False)
        session = _sessions().get_execution_session(project, state['session_id'])
        _project_execution_action_to_plan(project, session, identity)


def view_action(action, state):
    """Read projection only: the original execution's status/receipt stays immutable."""
    view = dict(action)
    for key in ('merged_into_action_id', 'merged_sources', 'merge_review_status'):
        view[key] = state.get(key)
    if state.get('merged_sources') and action.get('execution_run_id') == state.get('merged_base_execution_run_id'):
        view.update(status='needs_attention', result_status='not_reviewed', result_digest=None,
                    output_dir=state['root_dir'],
                    summary='Tasks and results have been merged. Review each execution history, read the merged artifacts, and verify the overall completion criteria. Merging does not verify analysis completion.',
                    output_bundle={**(action.get('output_bundle') or {}), 'root_path': state['root_dir']})
    return view


def propose_undo(project, previous, scope, specialist, chat_run=''):
    if previous.get('undone_by') or previous['status'] not in {'succeeded', 'partial', 'failed', 'stopped'} or previous.get('undo_of'):
        raise ValueError('This task merge cannot be undone')
    with bundles.transaction(project):
        row = deepcopy(previous)
        row.update(operation_id='pfo_' + uuid.uuid4().hex, operation='undo_task_merge', undo_of=previous['operation_id'],
                   scope_key=scope, specialist_instance_id=specialist, chat_run_id=chat_run,
                   status='pending', created_at=time.time(), expires_at=time.time() + 900)
        for key in ('merge_after', 'error', 'runtime_task_id', 'result', 'undone_by'):
            row.pop(key, None)
        validate(project, row)
        items = []
        for item in reversed(previous['items']):
            if item.get('phase') != 'done':
                if item.get('phase'):
                    raise ValueError('Resume the interrupted file publication before requesting undo')
                continue
            src = bundles.safe_path(project, item['destination'], internal=True)
            dest = bundles.safe_path(project, item['source'], internal=True)
            if not src.is_file() or dest.exists() or changes._stamp(src) != item['published_stamp']:
                raise ValueError('Undo conflicts with newer files; nothing will be overwritten')
            inverse = {k: deepcopy(item[k]) for k in ('identity', 'control_file') if k in item}
            inverse.update(source=item['destination'], destination=item['source'], stamp=changes._stamp(src), expected_sha256=item['sha256'])
            items.append(inverse)
        row['items'] = items
        row['progress'] = {'completed': 0, 'total': len(items), 'bytes': sum(i['stamp']['bytes'] for i in items)}
        row['plan_hash'] = changes._plan_hash(row)
        _files()._save(project, row)
        _files()._audit(project, row, 'pending')
        return {'ok': False, **_files()._public(row)}
