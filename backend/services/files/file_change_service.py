"""Approved, resumable result-file changes on the existing durable Runtime runner.

Plans and receipts share project_file_ops with Chat file operations. A plan never
grants permission to the model: only the UI decision endpoint queues execution.
"""
from __future__ import annotations

import hashlib
import json
import os
import time
import uuid
from functools import lru_cache
from pathlib import Path

from backend.services.files import task_bundle_service as bundles
from backend.services.files import file_location_service as locations

MAX_ENTRIES = 10000
ACTIVE = {'queued', 'running'}


def _files():
    from backend.services.files import project_chat_file_service
    return project_chat_file_service


def _stamp(path):
    st = path.stat()
    return {'bytes': st.st_size, 'mtime_ns': st.st_mtime_ns, 'inode': st.st_ino, 'device': st.st_dev}


def _safe(project, path):
    return bundles.safe_path(project, path, internal=path.startswith('.biolab/session_engine/project_file_ops/'))


def _item_path(project, row, path):
    if row.get('task_merge'):
        if not path.startswith('outputs/'):
            raise ValueError('Task merge paths must stay under project outputs')
        return bundles.safe_path(project, path, internal=True)
    return _safe(project, path)


def _overlap(a, b):
    return a == b or a.startswith(b.rstrip('/') + '/') or b.startswith(a.rstrip('/') + '/')


@lru_cache(maxsize=64)
def _active_paths(filename, mtime_ns, size):
    raw = bundles.read_json(Path(filename))
    result = []
    for action in raw.get('actions') or [raw.get('current_action') or {}]:
        if action.get('status') not in bundles.BUSY:
            continue
        uses = [action.get('output_dir'), action.get('runtime_output_dir'), action.get('task_root_dir'), *(action.get('inputs') or [])]
        uses += [r.get('path') for r in action.get('input_refs') or [] if isinstance(r, dict)]
        result.append((action.get('task_no') or action.get('action_id'), uses))
    return result


def assert_idle(project, paths, *, excluding=''):
    """Check owners AND other running tasks consuming these paths, not just names."""
    files = _files()
    for state in bundles.states(project):
        if state.get('latest_status') in bundles.BUSY and any(_overlap(p, state['root_dir']) for p in paths):
            raise ValueError('Stop the active task before modifying its inputs or outputs')
    for directory in ('.biolab/sessions/execution', '.biolab/execution_sessions'):
        folder = bundles.safe_path(project, directory, internal=True)
        for filename in folder.glob('*/session.json'):
            stat = filename.stat()
            for task, uses in _active_paths(str(filename), stat.st_mtime_ns, stat.st_size):
                for value in uses:
                    value = value.get('path') if isinstance(value, dict) else value
                    if not value:
                        continue
                    value = str(value).replace('\\', '/').removeprefix('/workspace/project_data/')
                    if any(_overlap(p, value) for p in paths):
                        raise ValueError(f"Active task {task} uses these files; stop it first")
    assert_no_change_in_progress(project, paths, excluding=excluding)


def assert_no_change_in_progress(project, paths, *, excluding=''):
    for filename in _files()._store(project).glob('*/operation.json'):
        summary = filename.with_name('summary.json')
        row = bundles.read_json(summary if summary.exists() else filename)
        excluded = {excluding}
        if excluding:
            own = _files().operation_receipt(project, 'project', excluding)
            if own.get('undo_of'):
                excluded.add(own['undo_of'])
        locked = row.get('status') in ACTIVE or (row.get('merge_preview') and row.get('status') in {'partial', 'failed', 'stopped'} and not row.get('undone_by'))
        if row.get('operation_id') in excluded or not locked:
            continue
        targets = [row.get('path'), row.get('destination')]
        if any(a and b and _overlap(a, b) for a in paths for b in targets):
            raise ValueError('A file change is in progress on these inputs/outputs; wait for its receipt')


def _enumerate(project, source):
    files = _files()
    if source.name in files.CONTROL_NAMES:
        raise ValueError('Task control files cannot be moved or deleted')
    if source.is_file():
        return [source], []
    if not source.is_dir():
        raise ValueError('Source not found')
    found, skipped, count = [], [], 0
    for root, dirs, names in os.walk(source, followlinks=False):
        for name in list(dirs):
            path = Path(root) / name
            if path.is_symlink():
                raise ValueError('Symbolic links are not supported')
            if name.startswith('.'):
                dirs.remove(name)
                skipped.append(files._rel(project, path))
        for name in names:
            count += 1
            if count > MAX_ENTRIES:
                raise ValueError('Select at most 10000 files per change')
            path = Path(root) / name
            if path.is_symlink():
                raise ValueError('Symbolic links are not supported')
            if name.startswith('.') or name in files.CONTROL_NAMES:
                skipped.append(files._rel(project, path))
            else:
                found.append(path)
    return sorted(found), skipped


def _plan_hash(row):
    value = {k: row.get(k) for k in ('operation', 'path', 'destination', 'items', 'skipped', 'undo_of')}
    for key in ('trash_dirs', 'restore_dirs'):
        if key in row:
            value[key] = row[key]
    if row.get('task_merge'):
        value.update(task_merge=row['task_merge'], merge_preview=row['merge_preview'])
    # Exclude execution progress from the approved content hash.
    value['items'] = [{k: v for k, v in item.items() if k not in {'phase', 'sha256', 'published_stamp'}} for item in value['items']]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def propose(project, *, scope_key, specialist_instance_id, chat_run_id='', operation, path='', destination='', operation_id='', **unused):
    files = _files()
    with bundles.transaction(project):
        change_id = 'pfo_' + uuid.uuid4().hex
        items, skipped, trash_dirs, restore_dirs = [], [], [], []
        if operation == 'undo':
            previous = files.operation_receipt(project, scope_key, operation_id)
            if previous.get('task_merge'):
                from backend.services.files.task_merge_service import propose_undo
                return propose_undo(project, previous, scope_key, specialist_instance_id, chat_run_id)
            if previous.get('status') not in {'succeeded', 'partial', 'failed', 'stopped'} or not previous.get('managed_change'):
                raise ValueError('No finished managed file change to undo')
            if previous.get('undone_by'):
                raise ValueError('This change already has an undo receipt')
            for item in reversed(previous['items']):
                if item.get('phase') != 'done':
                    continue
                src = _safe(project, item['destination'])
                target = files._path(project, item['source'])
                if not src.is_file() or target.exists():
                    raise ValueError('Undo conflicts with current files; nothing will be overwritten')
                if _stamp(src) != item['published_stamp']:
                    raise ValueError('File changed since this operation; undo will not overwrite newer work')
                items.append({'source': item['destination'], 'destination': item['source'], 'stamp': _stamp(src),
                              'identity': item['identity'], 'expected_sha256': item['sha256']})
            path, destination = previous.get('destination') or previous['path'], previous['path']
            restore_dirs = list(previous.get('removed_dirs') or [])
            for directory in restore_dirs:
                if files._path(project, directory).exists():
                    raise ValueError('Undo directory is occupied; nothing will be overwritten')
        else:
            source = files._path(project, path)
            if source == files._root(project):
                raise ValueError('Cannot operate on the project root')
            path = files._rel(project, source)
            if not path.startswith('outputs/'):
                raise ValueError('Managed changes only reorganize outputs; raw inputs are protected')
            target = files._path(project, destination) if operation != 'trash' else files._store(project) / change_id / 'trash'
            if operation != 'trash':
                destination = files._rel(project, target)
                if not destination.startswith('outputs/') or _overlap(path, destination):
                    raise ValueError('Choose separate source/destination paths under outputs')
                if operation == 'merge' and (not source.is_dir() or not target.is_dir()):
                    raise ValueError('merge requires two existing result folders')
                if operation == 'move' and target.exists():
                    raise ValueError('Destination exists; use merge for folders or choose a new name')
            found, skipped = _enumerate(project, source)
            if operation == 'trash' and source.is_dir():
                if skipped:
                    raise ValueError('This folder contains protected task control or hidden files. Recycle the entire task, or select regular result files.')
                if any(not s.get('deleted') and _overlap(path, s['root_dir']) and s['root_dir'].startswith(path + '/')
                       for s in bundles.states(project)):
                    raise ValueError('This folder contains task bundles. Recycle each task result folder separately.')
                trash_dirs = sorted((files._rel(project, Path(root)) for root, _, _ in os.walk(source)),
                                    key=lambda p: (-p.count('/'), p))
                if len(trash_dirs) > MAX_ENTRIES:
                    raise ValueError('Select at most 10000 directories per change')
            refs = bundles.artifact_refs(project)
            used = set()
            for file in found:
                dest = target / file.relative_to(source) if source.is_dir() else target
                if operation == 'trash' and source.is_file():
                    dest = target / source.name
                if dest.name in files.CONTROL_NAMES or any(part.startswith('.') for part in dest.relative_to(target.parent).parts) and operation != 'trash':
                    raise ValueError('Destination is a control path')
                suffix = source.name[:60]
                counter = 1
                original = dest
                while dest.exists() or str(dest) in used:
                    if operation != 'merge':
                        raise ValueError('Destination exists')
                    dest = original.with_name(f'{original.stem}__from_{suffix}_{counter}{original.suffix}')
                    counter += 1
                # Parent collisions (a file where a directory is needed) are not silently renamed.
                for parent in dest.parents:
                    if parent == target.parent:
                        break
                    if parent.exists() and not parent.is_dir():
                        raise ValueError('Destination parent is a file; choose a different folder')
                used.add(str(dest))
                relative = files._rel(project, file)
                items.append({'source': relative, 'destination': files._rel(project, dest), 'stamp': _stamp(file),
                              'identity': locations.identify(project, relative, refs=refs)})
        if not items and not trash_dirs and not restore_dirs:
            raise ValueError('No ordinary result files to change (task/control files are preserved)')
        assert_idle(project, [path, destination] if destination else [path])
        row = {'operation_id': change_id, 'managed_change': True, 'operation': operation,
               'scope_key': scope_key, 'specialist_instance_id': specialist_instance_id, 'chat_run_id': chat_run_id,
               'path': path, 'destination': destination, 'items': items, 'skipped': skipped,
               'status': 'pending', 'created_at': time.time(), 'expires_at': time.time() + 900,
               'undo_of': operation_id if operation == 'undo' else None,
               'progress': {'completed': 0, 'total': len(items), 'bytes': sum(i['stamp']['bytes'] for i in items)}}
        if trash_dirs:
            row['trash_dirs'] = trash_dirs
        if restore_dirs:
            row['restore_dirs'] = restore_dirs
        row['plan_hash'] = _plan_hash(row)
        files._save(project, row)
        files._audit(project, row, 'pending')
        return {'ok': False, 'project_file_result': True, **files._public(row),
                'reason': 'Awaiting exact file-change confirmation, not a task card. No files moved yet.'}


def decide(project, row, approve):
    files = _files()
    if not approve:
        row['status'] = 'cancelled'
        files._save(project, row)
        files._audit(project, row, 'cancelled')
        return {'ok': True, **files._public(row)}
    try:
        if time.time() > row['expires_at'] or row['plan_hash'] != _plan_hash(row):
            raise ValueError('Approval expired or plan changed; request a new preview')
        assert_idle(project, [row['path'], row.get('destination') or row['path']], excluding=row['operation_id'])
        if row.get('task_merge'):
            from backend.services.files.task_merge_service import validate
            validate(project, row)
        for item in row['items']:
            if _stamp(_item_path(project, row, item['source'])) != item['stamp'] or _item_path(project, row, item['destination']).exists():
                raise ValueError('Files changed since preview; request a new preview')
        for directory in row.get('restore_dirs') or []:
            if files._path(project, directory).exists():
                raise ValueError('Restore directory is occupied; nothing will be overwritten')
        return _queue(project, row)
    except (OSError, ValueError) as exc:
        row.update(status='stale', error=str(exc))
        files._save(project, row)
        return {'ok': False, **files._public(row)}


def _queue(project, row):
    from backend.services.biolab.worker import worker_task_runner_service as runner
    row.update(status='queued', stop_requested=False)
    (_files()._store(project) / row['operation_id'] / 'stop.json').unlink(missing_ok=True)
    row.pop('error', None)
    _files()._save(project, row)
    if row.get('task_merge'):
        from backend.services.files.task_merge_service import lock_tasks
        lock_tasks(project, row)
    try:
        handle = runner.dispatch_task(run_change, {'project_path': project, 'operation_id': row['operation_id'],
            'scope_key': row['scope_key'], '_dispatch_idempotency_key': 'file-change:' + row['operation_id']})
    except Exception as exc:
        row.update(status='failed', error=f'Could not queue file operation: {exc}')
        _files()._save(project, row)
        raise
    row['runtime_task_id'] = handle.id
    _files()._save(project, row)
    _files()._audit(project, row, 'approved')
    return {'ok': True, **_files()._public(row)}


def control(project, scope, identity, operation):
    with bundles.transaction(project):
        row = _files().operation_receipt(project, scope, identity)
        if not row.get('managed_change'):
            raise ValueError('Only managed file changes support stop/resume')
        if operation == 'stop':
            bundles.write_json(_files()._store(project) / identity / 'stop.json', {'requested': True})
            return {'ok': True, **_files()._public(row)}
        if operation == 'resume' and row['status'] in {'partial', 'failed', 'stopped'}:
            assert_idle(project, [row['path'], row.get('destination') or row['path']], excluding=identity)
            if row.get('task_merge'):
                from backend.services.files.task_merge_service import validate
                validate(project, row)
            return _queue(project, row)
        raise ValueError('This operation cannot be resumed in its current state')


class Stopped(Exception):
    pass


def _check_stop(project, row):
    if (_files()._store(project) / row['operation_id'] / 'stop.json').exists():
        raise Stopped('Stopped; already verified file changes are preserved')


def _hash(project, row, path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(8 * 1024 * 1024):
            digest.update(chunk)
            _check_stop(project, row)
    return digest.hexdigest()


def run_change(payload):
    """Importable durable runner target. Recovery is per file, never blind rerun."""
    files = _files()
    project, identity, scope = payload['project_path'], payload['operation_id'], payload['scope_key']
    # A distinct lock serializes lease-recovery attempts without holding the project lock during hashing.
    import fcntl
    lock_path = files._store(project) / bundles._key(identity) / 'runner.lock'
    with lock_path.open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        row = files.operation_receipt(project, scope, identity)
        if row['status'] not in ACTIVE:
            return files._public(row)
        row['status'] = 'running'
        files._save(project, row)
        try:
            if row['plan_hash'] != _plan_hash(row):
                raise ValueError('Approved file plan was modified')
            if row.get('task_merge'):
                from backend.services.files.task_merge_service import validate
                validate(project, row)
            for number, item in enumerate(row['items']):
                if item.get('phase') == 'done':
                    continue
                _check_stop(project, row)
                source, dest = _item_path(project, row, item['source']), _item_path(project, row, item['destination'])
                if not item.get('phase'):
                    if _stamp(source) != item['stamp']:
                        raise ValueError(f'Source changed: {item["source"]}')
                    item['sha256'] = _hash(project, row, source)
                    if item.get('expected_sha256') and item['sha256'] != item['expected_sha256']:
                        raise ValueError('Undo file content changed')
                    item['phase'] = 'prepared'
                    files._save(project, row)
                with bundles.transaction(project):
                    assert_idle(project, [row['path'], row.get('destination') or row['path']], excluding=identity)
                    if item['phase'] == 'prepared':
                        if _stamp(source) != item['stamp']:
                            raise ValueError(f'Source changed: {item["source"]}')
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        if dest.exists():
                            if not os.path.samefile(source, dest):
                                raise ValueError('Destination occupied; no overwrite performed')
                        else:
                            # Atomic no-clobber publication on the single project filesystem.
                            # Cross-filesystem operations fail closed; never fall back to an unsafe copy/unlink.
                            os.link(source, dest)
                        item.update(phase='published', published_stamp=_stamp(dest))
                        files._save(project, row)
                    if _stamp(dest) != item['published_stamp']:
                        raise ValueError('Published file changed; manual review required')
                    if source.exists():
                        if not os.path.samefile(source, dest) or _stamp(source) != item['stamp']:
                            raise ValueError('Source changed after publication; not removed')
                        source.unlink()
                    if not item.get('control_file'):
                        locations.relocate(project, item['identity'], item['destination'], identity, item['sha256'],
                                           trashed=row['operation'] == 'trash')
                    item['phase'] = 'done'
                    row['progress']['completed'] = sum(i.get('phase') == 'done' for i in row['items'])
                    files._save(project, row)
            if row.get('task_merge'):
                from backend.services.files.task_merge_service import finalize
                _check_stop(project, row)
                finalize(project, row)
            if row.get('trash_dirs') or row.get('restore_dirs'):
                with bundles.transaction(project):
                    assert_idle(project, [row['path']], excluding=identity)
                    for directory in reversed(row.get('restore_dirs') or []):
                        _check_stop(project, row)
                        target = files._path(project, directory)
                        if target.exists() and not target.is_dir():
                            raise ValueError('Restore directory is occupied')
                        target.mkdir(parents=True, exist_ok=True)
                    for directory in row.get('trash_dirs') or []:
                        _check_stop(project, row)
                        target = files._path(project, directory)
                        if target.exists():
                            # Never recursively remove contents added after the approved preview.
                            target.rmdir()
                        if directory not in row.setdefault('removed_dirs', []):
                            row['removed_dirs'].append(directory)
                            files._save(project, row)
            row['status'] = 'succeeded'
            if row.get('undo_of'):
                previous = files.operation_receipt(project, scope, row['undo_of'])
                previous['undone_by'] = identity
                files._save(project, previous)
        except (OSError, ValueError, Stopped) as exc:
            row['status'] = 'stopped' if isinstance(exc, Stopped) else ('partial' if any(i.get('phase') for i in row['items']) else 'failed')
            row['error'] = str(exc)
        row['result'] = {'recoverable': bool(row.get('task_merge') or row.get('removed_dirs')) or any(i.get('phase') == 'done' for i in row['items']),
                         'verified_files': row['progress']['completed'], 'task_states_unchanged': not bool(row.get('task_merge')),
                         'analysis_completion_not_granted': True}
        files._save(project, row)
        files._audit(project, row, row['status'])
        return files._public(row)
