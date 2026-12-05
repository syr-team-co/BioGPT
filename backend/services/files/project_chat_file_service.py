"""Small project-file operations for Chat, separate from scientific task contracts.

The model may request, but cannot approve, a destructive operation. Approval
freezes exact arguments and filesystem fingerprints in server-owned metadata.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import uuid
from pathlib import Path

from backend.services.files import task_bundle_service as bundles

MAX_FILES = 500
MAX_BYTES = 256 * 1024 * 1024
MAX_TEXT = 128 * 1024
CONTROL_NAMES = {"task_card.json", "contract.json", "run.json", "events.jsonl"}
TOOL_SPEC = {"type": "function", "function": {
    "name": "project_files",
    "description": "Read/list project files, write a small summary, copy, move/rename, merge result folders, trash, undo, stop/resume a file change, or read history/receipt WITHOUT an analysis task card. merge physically MOVES ordinary files from path into destination, preserving both conflicting names and task/provenance records; a README is NOT a folder merge. Paths are project-relative or under /workspace/project_data. Destructive changes return pending UI approval; never approve yourself or bypass via shell. Trashing an exact registered task root recycles the ENTIRE task card, results and historical runs together, explicitly shown in task_recycle; trashing an ordinary file/subfolder only recycles that selection. Reorganized or merged task roots must undo those changes first. Managed file operations then run in the background until the receipt succeeds. receipt/history items paginate by offset. Do not modify raw inputs, task metadata or active task inputs/outputs. A stopped/partial change must be inspected/resumed/undone by operation_id, never blindly repeated. Undo itself requires a new exact UI approval. This tool does not mark scientific tasks/milestones complete.",
    "parameters": {"type": "object", "properties": {
        "operation": {"type": "string", "enum": ["list", "read", "mkdir", "write", "copy", "move", "merge", "trash", "undo", "stop", "resume", "history", "receipt"]},
        "path": {"type": "string", "description": "Source/file path, directory for list/mkdir; default root for list."},
        "destination": {"type": "string", "description": "Exact new destination for copy/move. Folder copies need a new destination."},
        "content": {"type": "string", "description": "Complete UTF-8 text for write, at most 128 KiB."},
        "offset": {"type": "integer", "minimum": 0, "description": "Next entry offset (list) or byte offset (read) returned by this tool."},
        "operation_id": {"type": "string", "description": "Exact server operation ID to read its actual outcome."},
    }, "required": ["operation"], "additionalProperties": False},
}}


def _root(project: str) -> Path:
    root = Path(project).resolve()
    if not project or not root.is_dir():
        raise ValueError("A bound project folder is required")
    return root


def _path(project: str, value: str, *, allow_root=False) -> Path:
    text = str(value or "").replace("\\", "/")
    if text == "/workspace/project_data":
        text = ""
    elif text.startswith("/workspace/project_data/"):
        text = text[len("/workspace/project_data/"):]
    if allow_root and text in {"", "."}:
        return _root(project)
    return bundles.safe_path(project, text)


def _store(project: str) -> Path:
    return bundles.safe_path(project, '.biolab/session_engine/project_file_ops', internal=True)


def _rel(project: str, path: Path) -> str:
    return path.relative_to(_root(project)).as_posix()


def _stamp(path: Path, *, task_bundle: bool = False) -> dict:
    if not path.exists():
        return {"exists": False}
    if path.is_symlink():
        raise ValueError("Symbolic links are not supported")
    entries = [path]
    if path.is_dir():
        entries = []
        for root, dirs, files in os.walk(path, followlinks=False):
            for name in dirs + files:
                child = Path(root) / name
                if child.is_symlink():
                    raise ValueError("Folder operations cannot follow symbolic links")
                entries.append(child)
                if len(entries) > (10000 if task_bundle else MAX_FILES):
                    raise ValueError(f"Folder exceeds {10000 if task_bundle else MAX_FILES} entries; select a smaller set of results")
    total = 0
    rows = []
    for child in entries:
        stat = child.stat()
        total += stat.st_size if child.is_file() else 0
        if total > MAX_BYTES and not task_bundle:
            raise ValueError("Transfer exceeds 256 MiB; select smaller files or use an explicit bulk transfer")
        rows.append((str(child.relative_to(path)) if child != path else '.', stat.st_size, stat.st_mtime_ns, stat.st_ino))
    # Content hash also prevents same-size text replacement between preview/approval.
    content_hash = hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() and path.stat().st_size <= MAX_TEXT else None
    return {"exists": True, "directory": path.is_dir(), "bytes": total,
            "digest": hashlib.sha256(json.dumps(sorted(rows)).encode()).hexdigest(), "content_hash": content_hash}


def _guard(project: str, path: Path, operation: str) -> dict | None:
    from backend.services.files import file_change_service as changes, file_location_service as locations
    changes.assert_no_change_in_progress(project, [_rel(project, path)])
    located = locations.locate(project, _rel(project, path))
    if located and located.get('producer_action_id'):
        raise ValueError('Registered task results are preserved; use managed move/trash/merge or copy to a new folder')
    if path == _root(project) or path.name in CONTROL_NAMES:
        raise ValueError("Project root and task control files cannot be modified through Chat")
    if path.is_dir():
        count = 0
        for root, dirs, files in os.walk(path):
            count += len(dirs) + len(files)
            if count > MAX_FILES:
                raise ValueError('Folder exceeds 500 entries; select a smaller operation')
            if any(name.startswith('.') for name in dirs + files):
                raise ValueError("Folder contains hidden control files; select ordinary result files instead")
    exact = None
    for state in bundles.states(project):
        if state.get('deleted'):
            continue
        task = bundles.safe_path(project, state['root_dir'])
        if task == path:
            exact = state
        if task.is_relative_to(path) and task != path:
            raise ValueError("Folder contains task bundles; operate on each task folder individually")
        if path.is_relative_to(task) or task == path:
            if state.get('latest_status') in bundles.BUSY:
                raise ValueError("Stop the active task before modifying its results")
            if operation not in {'move', 'trash'} or path != task:
                # Preserve immutable task-run receipts and result evidence. The user
                # can copy results to a free folder and edit that copy without a card.
                raise ValueError("Registered task results are preserved; copy to a new folder before editing. Whole task folders can be moved or recycled with approval.")
    return exact


def _audit(project: str, row: dict, status: str) -> None:
    from backend.services.observer.observer_engine import observer_engine
    observer_engine.record(event_type=f'specialist.project_files.{status}',
        project_id=observer_engine.project_id_for_path(project), project_path=project,
        source='worker_chat.project_files', subject_type='specialist_instance', subject_id=row.get('specialist_instance_id') or 'unbound',
        payload={k: row.get(k) for k in ('operation_id', 'operation', 'path', 'destination', 'chat_run_id', 'scope_key', 'status', 'content_hash', 'plan_hash', 'progress', 'backup_path', 'error')},
        correlation_id=row.get('chat_run_id') or row['operation_id'],
        idempotency_key=f"project-files:{row['operation_id']}:{status}")


def _save(project: str, row: dict) -> None:
    bundles.write_json(_store(project) / bundles._key(row['operation_id']) / 'operation.json', row)
    bundles.write_json(_store(project) / bundles._key(row['operation_id']) / 'summary.json', _public(row))


def _public(row: dict, offset: int = 0) -> dict:
    result = {k: row[k] for k in ('operation_id', 'operation', 'path', 'destination', 'status', 'expires_at', 'backup_path', 'error', 'result', 'created_at', 'content_preview', 'scope_key', 'managed_change', 'plan_hash', 'progress', 'runtime_task_id', 'undo_of', 'undone_by') if k in row}
    if row.get('merge_preview'):
        result['merge_preview'] = row['merge_preview']
    if row.get('task_recycle'):
        result['task_recycle'] = row['task_recycle']
    if row.get('trash_dirs') or row.get('remove_directory'):
        result['remove_directory'] = True
    if row.get('managed_change'):
        items = row.get('items') or []
        result['items'] = []
        for item in items[offset:offset + 20]:
            entry = {k: v for k, v in item.items() if k in {'source', 'destination', 'phase', 'sha256'}}
            if result['items'] and len(json.dumps({**result, 'items': [*result['items'], entry]}, ensure_ascii=False)) > 6000:
                break
            result['items'].append(entry)
        result['item_count'] = row.get('item_count', len(items))
        result['skipped_count'] = row.get('skipped_count', len(row.get('skipped') or []))
        if offset + len(result['items']) < result['item_count']:
            result['next_offset'] = offset + len(result['items'])
    return result


def operation_receipt(project: str, scope: str, operation_id: str) -> dict:
    row = bundles.read_json(_store(project) / bundles._key(operation_id) / 'operation.json')
    if not row or (scope != 'project' and row.get('scope_key') != scope):
        raise ValueError("File operation was not found for this Specialist")
    return row


def recent_operations(project: str, scope: str, offset: int = 0) -> list[dict]:
    store = _store(project)
    rows = [bundles.read_json(p.with_name('summary.json') if p.with_name('summary.json').exists() else p)
            for p in store.glob('*/operation.json') if not p.is_symlink() and not p.parent.is_symlink()]
    return [_public(row) for row in sorted(rows, key=lambda r: r.get('created_at', 0), reverse=True)
            if scope == 'project' or row.get('scope_key') == scope][offset:offset + 20]


def _apply(project: str, row: dict) -> dict:
    from backend.services.mapcore.binding import require_legacy
    require_legacy(project, 'Legacy file mutation')
    source = _path(project, row['path'])
    destination = _path(project, row['destination']) if row.get('destination') else source
    operation = row['operation']
    if row.get('task_recycle'):
        task = row['task_recycle']
        bundles.delete_task(project, task['action_id'], task['version'])
        row['task_action_id'] = task['action_id']
        return {'path': row['path'], 'affected_session_ids': [task['session_id']], 'recoverable': True}
    task = _guard(project, source if operation in {'move', 'trash'} else destination, operation)
    if operation == 'move':
        _guard(project, destination, 'write')
    affected = []
    if operation == 'mkdir':
        destination.mkdir(parents=True, exist_ok=True)
    elif operation == 'move' and task:
        bundles.relocate(project, task['action_id'], _rel(project, destination))
        affected.append(task['session_id'])
    elif operation == 'trash' and task:
        from backend.services.biolab.worker import worker_execution_session_service as sessions
        action = sessions.get_execution_action(project, task['session_id'], task['action_id'])
        bundles.delete_task(project, task['action_id'], action['version'])
        row['task_action_id'] = task['action_id']
        affected.append(task['session_id'])
    else:
        destination.parent.mkdir(parents=True, exist_ok=True)
        if operation in {'trash', 'write', 'copy'} and destination.exists():
            backup = _store(project) / row['operation_id'] / 'backup' / destination.name
            backup.parent.mkdir(parents=True, exist_ok=True)
            if operation == 'trash':
                os.rename(destination, backup)
            else:
                shutil.copy2(destination, backup)
            row['backup_path'] = _rel(project, backup)
        if operation == 'write':
            content = ( _store(project) / row['operation_id'] / 'content.txt').read_bytes()
            if hashlib.sha256(content).hexdigest() != row.get('content_hash'):
                raise ValueError('Pending write content changed; request a new operation')
            temporary = destination.with_name('.' + destination.name + '.' + row['operation_id'])
            try:
                temporary.write_bytes(content)
                os.replace(temporary, destination)
            finally:
                temporary.unlink(missing_ok=True)
        elif operation == 'copy':
            if source.is_dir():
                # A copied results folder must not duplicate the original card ID.
                shutil.copytree(source, destination, ignore=shutil.ignore_patterns('task_card.json', '.*'))
            else:
                shutil.copy2(source, destination)
        elif operation == 'move':
            os.rename(source, destination)
    return {'path': _rel(project, destination), 'affected_session_ids': affected,
            'copied_task_card': False, 'recoverable': bool(row.get('backup_path') or row.get('task_action_id'))}


def _task_recycle_context(project: str, path: Path) -> dict | None:
    from backend.services.biolab.worker import worker_execution_session_service as sessions
    from backend.services.files import file_change_service as changes, file_location_service as locations
    relative = _rel(project, path)
    states = [s for s in bundles.states(project) if not s.get('deleted')]
    task = next((s for s in states if s['root_dir'] == relative), None)
    if not task:
        return None
    if task.get('merged_into_action_id') or task.get('merged_sources'):
        raise ValueError('This task is part of a merge. Undo the merge before recycling the entire task.')
    if any(s['root_dir'].startswith(relative + '/') for s in states):
        raise ValueError('This folder contains other tasks. Recycle them separately.')
    changes.assert_idle(project, [relative])
    locations.assert_bundle_not_reorganized(project, relative)
    if not path.is_dir():
        raise ValueError('The task folder does not exist. Wait for folder synchronization.')
    owner = bundles.read_json(path / 'task_card.json')
    if owner.get('action_id') != task['action_id']:
        raise ValueError('The task folder identity does not match. Recycling is blocked.')
    action = sessions.get_execution_action(project, task['session_id'], task['action_id']) or {}
    if not action.get('version'):
        raise ValueError('The task execution record is incomplete. Recycling is blocked.')
    return {'action_id': task['action_id'], 'task_no': task.get('task_no'), 'session_id': task['session_id'],
            'title': action.get('title'), 'version': action['version'], 'status': action.get('status'),
            'execution_run_id': action.get('execution_run_id')}


def assert_tree_trash_allowed(project: str, value: str) -> None:
    """The project tree only recycles known results, never unknown/raw input roots."""
    path = _path(project, value)
    relative = _rel(project, path)
    if not relative.startswith('outputs/') and not any(
            not s.get('deleted') and s['root_dir'] == relative for s in bundles.states(project)):
        raise ValueError('Raw inputs are protected. Only results under outputs or registered task result folders can be recycled here.')


def project_files(project: str, *, scope_key: str, specialist_instance_id: str, chat_run_id: str = '', **args) -> dict:
    from backend.services.mapcore.binding import require_legacy
    require_legacy(project, 'Legacy project file tool')
    _root(project)
    if not scope_key:
        raise ValueError('A Specialist chat scope is required')
    op = args.get('operation')
    if op == 'trash':
        path = _path(project, args.get('path', ''))
        with bundles.transaction(project):
            task = _task_recycle_context(project, path)
            if task:
                row = dict(operation_id='pfo_' + uuid.uuid4().hex, operation='trash', path=_rel(project, path),
                           scope_key=scope_key, specialist_instance_id=specialist_instance_id, chat_run_id=chat_run_id,
                           task_recycle=task, source_stamp=_stamp(path, task_bundle=True), status='pending',
                           created_at=time.time(), expires_at=time.time() + 900)
                _save(project, row)
                _audit(project, row, 'pending')
                return {'ok': False, 'project_file_result': True, **_public(row)}
    if op == 'history':
        offset = max(0, int(args.get('offset') or 0))
        rows = []
        for item in recent_operations(project, 'project', offset):
            brief = {k: item[k] for k in ('operation_id', 'operation', 'path', 'destination', 'status', 'progress') if k in item}
            if rows and len(json.dumps([*rows, brief], ensure_ascii=False)) > 6000:
                break
            rows.append(brief)
        return {'ok': True, 'project_file_result': True, 'operations': rows, 'next_offset': offset + len(rows)}
    if op == 'receipt':
        return {'ok': True, 'project_file_result': True, **_public(operation_receipt(project, 'project', args.get('operation_id', '')), max(0, int(args.get('offset') or 0)))}
    if op in {'stop', 'resume'}:
        from backend.services.files.file_change_service import control
        return control(project, scope_key, args.get('operation_id', ''), op)
    if op in {'merge', 'undo'} or (op in {'move', 'trash'} and str(args.get('path', '')).removeprefix('/workspace/project_data/').startswith('outputs/')):
        from backend.services.files.file_change_service import propose
        return propose(project, scope_key=scope_key, specialist_instance_id=specialist_instance_id, chat_run_id=chat_run_id, **args)
    path = _path(project, args.get('path', ''), allow_root=op == 'list')
    offset = max(0, int(args.get('offset') or 0))
    if op in {'read', 'list'}:
        if op == 'list':
            if not path.is_dir():
                raise ValueError('Directory not found')
            entries = sorted((p for p in path.iterdir() if not p.name.startswith('.') and not p.is_symlink()), key=lambda p: (not p.is_dir(), p.name))
            result = {'entries': [], 'total': len(entries)}
            for p in entries[offset:offset + 30]:
                item = {'name': p.name, 'path': _rel(project, p), 'directory': p.is_dir(), 'bytes': p.stat().st_size if p.is_file() else None}
                if len(json.dumps(result, ensure_ascii=False)) + len(json.dumps(item, ensure_ascii=False)) > 6000:
                    break
                result['entries'].append(item)
            end = offset + len(result['entries'])
            if end < len(entries):
                result['next_offset'] = end
        else:
            if not path.is_file():
                raise ValueError('File not found')
            with path.open('rb') as stream:
                stream.seek(offset)
                raw = stream.read(2800)
            if b'\x00' in raw or path.suffix.lower() in {'.gz', '.rds', '.pdf', '.docx', '.xlsx', '.png', '.jpg'}:
                raise ValueError('Not plain UTF-8 text; use a format-aware inspection tool or read its text report')
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError as exc:
                if exc.reason != 'unexpected end of data' or exc.start == 0:
                    raise ValueError('File is not UTF-8 text; use a format-aware inspection') from exc
                text = raw[:exc.start].decode('utf-8')
            consumed = len(text.encode('utf-8'))
            if raw and consumed == 0:
                raise ValueError('File is not readable UTF-8 text')
            result = {'content': text, 'offset': offset, 'bytes': path.stat().st_size}
            if offset + consumed < path.stat().st_size:
                result['next_offset'] = offset + consumed
        row = {'operation_id': 'pfo_' + uuid.uuid4().hex, 'operation': op, 'path': _rel(project, path), 'scope_key': scope_key,
               'specialist_instance_id': specialist_instance_id, 'chat_run_id': chat_run_id, 'status': 'succeeded'}
        _audit(project, row, 'succeeded')
        return {'ok': True, 'project_file_result': True, 'status': 'succeeded', 'path': row['path'], **result}
    if op not in {'mkdir', 'write', 'copy', 'move', 'trash'}:
        raise ValueError('Unsupported project file operation')
    with bundles.transaction(project):
        destination = _path(project, args.get('destination', '')) if op in {'copy', 'move'} else path
        _guard(project, path if op in {'move', 'trash'} else destination, op)
        if op == 'move':
            _guard(project, destination, 'write')
        if op in {'copy', 'move'}:
            if path == destination or destination.is_relative_to(path) or path.is_relative_to(destination):
                raise ValueError('Source and destination must be separate non-nested paths')
            if not path.exists():
                raise ValueError('Source not found')
            if destination.exists() and (path.is_dir() or destination.is_dir() or op == 'move'):
                raise ValueError('Use a new destination; folder merging never silently replaces a directory')
        if op == 'trash' and not path.exists():
            raise ValueError('File or folder not found')
        if op == 'write' and destination.is_dir():
            raise ValueError('write needs a file path')
        content = str(args.get('content') or '').encode('utf-8')
        if len(content) > MAX_TEXT:
            raise ValueError('Text is too large for a lightweight Chat write')
        row = dict(operation_id='pfo_' + uuid.uuid4().hex, operation=op, path=_rel(project, path),
            destination=_rel(project, destination) if destination != path else '', scope_key=scope_key,
            specialist_instance_id=specialist_instance_id, chat_run_id=chat_run_id,
            source_stamp=_stamp(path), destination_stamp=_stamp(destination), created_at=time.time(), expires_at=time.time() + 900,
            content_hash=hashlib.sha256(content).hexdigest() if op == 'write' else None)
        if op == 'write':
            row['content_preview'] = content.decode('utf-8')[:1200]
        if op == 'write':
            content_file = _store(project) / row['operation_id'] / 'content.txt'
            content_file.parent.mkdir(parents=True, exist_ok=True)
            content_file.write_bytes(content)
        needs_approval = op in {'move', 'trash'} or (op in {'write', 'copy'} and destination.exists())
        row['status'] = 'pending' if needs_approval else 'executing'
        _save(project, row)
        _audit(project, row, row['status'])
        if needs_approval:
            return {'ok': False, 'project_file_result': True, **_public(row), 'reason': 'Awaiting the user’s file-operation confirmation in Chat; no task card needed. Do not repeat or execute this operation through another tool.'}
        return _execute(project, row)


def _execute(project: str, row: dict) -> dict:
    try:
        row['result'] = _apply(project, row)
        row['status'] = 'succeeded'
    except (OSError, ValueError) as exc:
        row.update(status='failed', error=str(exc))
    _save(project, row)
    _audit(project, row, row['status'])
    return {'ok': row['status'] == 'succeeded', 'project_file_result': True, **_public(row)}


def decide(project: str, scope: str, operation_id: str, *, approve: bool) -> dict:
    """UI-only entry point. Never exposed as an LLM tool."""
    with bundles.transaction(project):
        row = operation_receipt(project, scope, operation_id)
        if row['status'] != 'pending':
            return {'ok': row['status'] in {'succeeded', 'queued', 'running'}, **_public(row)}
        if row.get('managed_change'):
            from backend.services.files.file_change_service import decide as decide_change
            return decide_change(project, row, approve)
        if row.get('task_recycle') and approve:
            source = _path(project, row['path'])
            try:
                if (time.time() > row['expires_at'] or _task_recycle_context(project, source) != row['task_recycle']
                        or _stamp(source, task_bundle=True) != row['source_stamp']):
                    raise ValueError('The task or files have changed. Preview again before confirming recycling.')
            except (OSError, ValueError) as exc:
                row.update(status='stale', error=str(exc))
                _save(project, row)
                return {'ok': False, **_public(row)}
            row['status'] = 'executing'
            _save(project, row)
            _audit(project, row, 'approved')
            return _execute(project, row)
        if not approve:
            row['status'] = 'cancelled'
        else:
            source = _path(project, row['path'])
            destination = _path(project, row['destination']) if row.get('destination') else source
            if time.time() > row['expires_at'] or _stamp(source) != row['source_stamp'] or _stamp(destination) != row['destination_stamp']:
                row.update(status='stale', error='File changed or approval expired; inspect again before requesting a new operation')
            else:
                row['status'] = 'executing'
                _save(project, row)
                _audit(project, row, 'approved')
                return _execute(project, row)
        _save(project, row)
        _audit(project, row, row['status'])
        return {'ok': row['status'] == 'cancelled', **_public(row)}


def restore(project: str, scope: str, operation_id: str) -> dict:
    with bundles.transaction(project):
        row = operation_receipt(project, scope, operation_id)
        if row['status'] != 'succeeded' or not (row.get('backup_path') or row.get('task_action_id')):
            raise ValueError('No recoverable backup for this operation')
        destination = _path(project, row.get('destination') or row['path'])
        if destination.exists():
            raise ValueError('Restore destination exists; move that file aside first. It will not be overwritten.')
        if row.get('task_action_id'):
            bundles.restore(project, row['task_action_id'])
        else:
            _guard(project, destination, 'write')
            backup = bundles.safe_path(project, row['backup_path'], internal=True)
            destination.parent.mkdir(parents=True, exist_ok=True)
            os.rename(backup, destination)
        row['status'] = 'restored'
        row.setdefault('result', {})['recoverable'] = False
        _save(project, row)
        _audit(project, row, 'restored')
        return {'ok': True, **_public(row)}
