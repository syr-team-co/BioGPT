"""Human saves and external observations share File Service authority.

Content versions are not task-plan versions or verified scientific artifacts.
Uploads are staged before taking a SQL path lease. Recovery never overwrites
unexpected bytes. External observations never mutate the user's filesystem.
"""
import os
import uuid
from copy import deepcopy
from pathlib import PurePosixPath
from sqlalchemy import select
from backend.services.mapcore import schema as db
from backend.services.mapcore.artifact_semantics import is_plan_output_placeholder

from backend.services.mapcore.events import Actor
from backend.services.mapcore.file_leases import assert_files_idle, assert_runtime_idle, overlap
from backend.services.mapcore.store import MapCoreConflict, fingerprint, now
from .mapcore_file_service import FILE_ACTOR
from .mapcore_filesystem import CONTROL_NAMES
from .studio_files import studio_path
UNKNOWN = object()


def stat_token(path):
    try:
        value = path.lstat()
        if path.is_symlink():
            return None
        if path.is_dir():
            return [value.st_dev, value.st_ino, 0, 0, 0, 'directory']
        if not path.is_file():
            return None
        return [value.st_dev, value.st_ino, value.st_size, value.st_mtime_ns, value.st_ctime_ns]
    except FileNotFoundError:
        return None


def stamp(fs, path):
    if not fs.ordinary_path(path).exists():
        return None
    rows = fs.manifest(path, internal=True)
    if len(rows) != 1 or rows[0]['directory']:
        raise ValueError('Select one regular file')
    return rows[0]


def same_content(left, right):
    return bool(left and right and left.get('sha256') == right.get('sha256')
                and left.get('bytes') == right.get('bytes'))


def safe_token(fs, path):
    try:
        return stat_token(fs.ordinary_path(path))
    except ValueError:
        return None  # an indexed file replaced with a symlink is unavailable


def index_entry(service, tx, path, token, *, operation_id, existing=UNKNOWN):
    # The index is keyed by location; stable provenance lives in artifact IDs.
    # Keep an old location as missing when a file moves, so recreating that name
    # cannot steal the moved file's index entry.
    if existing is not UNKNOWN and existing and existing['payload']['path'] != path:
        index_entry(service, tx, existing['payload']['path'], None, operation_id=operation_id, existing=existing)
        existing = UNKNOWN
    if existing is UNKNOWN:
        existing = tx.conn.execute(select(db.entities).where(
            db.entities.c.project_id == service.project_id, db.entities.c.entity_type == 'file_entry',
            db.entities.c.payload['path'].as_string() == path, db.entities.c.deleted.is_(False))).mappings().first()
    key = (existing or {}).get('entity_id') or 'file_' + fingerprint(path)[:40]
    old = service.store._entity(tx.conn, service.project_id, 'file_entry', key)
    data = {'path': path, 'stat': token, 'availability': 'present' if token else 'missing'}
    if old and old['payload'] == data:
        return
    tx.put('file_entry', key, data, expected_revision=(old or {}).get('revision', 0),
           actor=FILE_ACTOR, event_type='file.index_updated', operation_id=operation_id,
           idempotency_key=operation_id + ':index:' + key)


def update_artifacts(service, tx, source, destination, actual, operation_id):
    affected = []
    for row in service._rows(tx.conn, 'artifact'):
        data = deepcopy(row['payload'])
        if (data.get('path') != source or data.get('availability') in {'planned', 'trashed'}
                or is_plan_output_placeholder(data)):
            continue
        # The recorded digest belongs to the original execution. Never replace it
        # with a user's edit and call that edit a verified execution result.
        available = same_content(data, actual)
        data.update(path=destination, availability='available' if available else 'unavailable',
                    verification_issue='' if available else 'File changed or is missing; result needs revalidation')
        if source != destination:
            data['path_aliases'] = list(dict.fromkeys([*data.get('path_aliases', []), source]))
        if data == row['payload']:
            continue
        data['file_operation_id'] = operation_id
        tx.put('artifact', row['entity_id'], data, expected_revision=row['revision'],
               actor=FILE_ACTOR, event_type='artifact.moved' if source != destination else 'artifact.revalidated' if available else 'artifact.unavailable',
               operation_id=operation_id, idempotency_key=operation_id + ':' + row['entity_id'],
               owner_id=row['owner_id'], related_task_ids=[data.get('producer_action_id', '')])
        affected.append(row['entity_id'])
        for edge in service._rows(tx.conn, 'dependency'):
            if edge['payload'].get('artifact_id') != row['entity_id']:
                continue
            link = deepcopy(edge['payload'])
            link['input_ref'] = {**link.get('input_ref', {}), 'path': destination, 'availability': data['availability']}
            tx.put('dependency', edge['entity_id'], link, expected_revision=edge['revision'],
                   actor=FILE_ACTOR, event_type='dependency.updated', operation_id=operation_id,
                   idempotency_key=operation_id + ':dep:' + edge['entity_id'],
                   related_task_ids=[link['producer_id'], link['consumer_id']])
    return affected


def sync_managed_index(service, tx, payload, fs, verified_tokens):
    restoring_trash = payload['operation'] == 'restore' and payload['source'].startswith('.biolab/mapcore/trash/')
    source = payload['destination'] if restoring_trash else payload['source']
    for entry in service._rows(tx.conn, 'file_entry'):
        path = entry['payload']['path']
        if path != source and not path.startswith(source.rstrip('/') + '/'):
            continue
        target = payload['destination'] + path[len(source):]
        if payload['operation'] == 'trash':
            target = path
        index_entry(service, tx, target, None if payload['operation'] == 'trash' else verified_tokens.get(target),
                    operation_id=payload['operation_id'], existing=entry)
    if payload['operation'] != 'trash':
        for item in payload.get('manifest', []):
            target = payload['destination'] + (('/' + item['name']) if item['name'] != '.' else '')
            try:
                fs.ordinary_path(target)
                token = verified_tokens.get(target)
            except ValueError:
                continue
            index_entry(service, tx, target, token, operation_id=payload['operation_id'])


def save_stream(service, path, stream, *, actor, request_id=None, expected_sha=None, undo_of='', execute=True):
    if actor.kind != 'human':
        raise ValueError('Direct file saves require the human File Manager adapter')
    fs = service._filesystem()
    fs.ordinary_path(path)
    key = 'mwrite_' + fingerprint([actor.__dict__, request_id or uuid.uuid4().hex])[:40]
    with fs.runner_lock(key + '_prepare'):
        with service.store.read_snapshot() as conn:
            service._boundaries(conn, [path])
            if service.store._entity(conn, service.project_id, 'file_operation', key):
                raise MapCoreConflict('Save request already exists; inspect its receipt before retrying')
        before = stamp(fs, path)
        if expected_sha is not None and (before or {}).get('sha256', '') != expected_sha:
            raise MapCoreConflict('File changed since it was opened; reload before saving')
        incoming = f'.biolab/mapcore/content/{key}/incoming'
        after = fs.stage_stream(incoming, stream)
        with service.store.transaction(service.project_id) as tx:
            service.tasks._live(tx.conn)
            service._boundaries(tx.conn, [path])
            payload = dict(operation_id=key, operation='write', title='Save file: ' + path,
                           source=path, destination=path, incoming=incoming,
                           backup=f'.biolab/mapcore/content/{key}/before' if before else '',
                           before=before, after=after, status='ready' if execute else 'preview', origin='file_manager',
                           approved_by=actor.actor_id, requested_by=actor.__dict__,
                           created_at=now(), approved_at=now(), undo_of=undo_of or None,
                           entry_count=1, bytes=after['bytes'], related_task_ids=[],
                           affected_artifact_ids=list(service._artifacts(tx.conn, path)),
                           artifact_revisions=service._artifacts(tx.conn, path))
            payload['plan_hash'] = fingerprint(payload)
            receipt = service._save(tx, None, payload, 'file.change_approved' if execute else 'file.change_proposed', actor)
    return execute_write(service, key) if execute else receipt


def prepare_restore(service, prior, *, actor, request_id):
    if not prior.get('backup'):
        raise ValueError('This save has no previous content to restore')
    fs = service._filesystem()
    if not same_content(fs.manifest(prior['backup'], internal=True)[0], prior['before']):
        raise MapCoreConflict('Saved backup changed; restore stopped')
    with fs.path(prior['backup'], internal=True).open('rb') as stream:
        return save_stream(service, prior['destination'], stream, actor=actor,
                           request_id=request_id, expected_sha=prior['after']['sha256'],
                           undo_of=prior['operation_id'], execute=False)


def create_folder(service, path, *, actor):
    if actor.kind != 'human':
        raise ValueError('Folder creation requires the human File Manager adapter')
    fs = service._filesystem()
    if fs.ordinary_path(path).exists():
        raise MapCoreConflict('Folder already exists')
    key = 'mkdir_' + uuid.uuid4().hex
    source = f'.biolab/mapcore/content/{key}/directory'
    with fs.parent_fd(source, create=True) as parent:
        os.mkdir('directory', dir_fd=parent)
        os.fsync(parent)
    manifest = fs.manifest(source, internal=True)
    with service.store.transaction(service.project_id) as tx:
        service.tasks._live(tx.conn)
        service._boundaries(tx.conn, [path])
        data = dict(operation_id=key, operation='mkdir', source=source, destination=path,
                    manifest=manifest, status='ready', origin='file_manager',
                    requested_by=actor.__dict__, approved_by=actor.actor_id, created_at=now(),
                    internal_source=True, internal_destination=True, artifact_revisions={},
                    affected_artifact_ids=[], artifact_availability={}, related_task_ids=[],
                    entry_count=1, bytes=0)
        data['plan_hash'] = fingerprint(data)
        service._save(tx, None, data, 'file.change_approved', actor)
    return service.execute(key)


def execute_write(service, operation_id):
    fs = service._filesystem()
    with fs.runner_lock(operation_id):
        with service.store.read_snapshot() as conn:
            row = service._record(conn, operation_id)
            data = deepcopy(row['payload'])
        if data['status'] == 'completed':
            return service._receipt(row)
        if data['status'] not in {'ready', 'recovery_required'}:
            raise ValueError('Save is not approved')
        try:
            path, incoming, backup = data['destination'], data['incoming'], data['backup']
            current = stamp(fs, path)
            if fs.path(incoming, internal=True).exists():
                if data['before'] and not fs.path(backup, internal=True).exists():
                    if current != data['before']:
                        raise MapCoreConflict('File changed after save preparation; no content overwritten')
                    fs.move_no_replace(path, backup)
                elif current is not None:
                    raise MapCoreConflict('Destination appeared during save; inspect recovery')
                if backup and fs.manifest(backup, internal=True)[0] != data['before']:
                    raise MapCoreConflict('Backup changed; recovery stopped')
                fs.move_no_replace(incoming, path)
            verified_token = stat_token(fs.ordinary_path(path))
            actual = stamp(fs, path)
            if actual != data['after']:
                raise MapCoreConflict('Saved content differs; inspect recovery')
            with service.store.transaction(service.project_id) as tx:
                service.tasks._live(tx.conn)
                if stat_token(fs.ordinary_path(path)) != verified_token:
                    raise MapCoreConflict('Saved file changed during verification; inspect recovery')
                latest = service._record(tx.conn, operation_id)
                if latest['revision'] != row['revision']:
                    raise MapCoreConflict('Save advanced concurrently')
                data['affected_artifact_ids'] = update_artifacts(service, tx, path, path, actual, operation_id)
                index_entry(service, tx, path, verified_token, operation_id=operation_id)
                if data.get('undo_of'):
                    prior = service._record(tx.conn, data['undo_of'])
                    if prior['payload'].get('reversed_by'):
                        raise MapCoreConflict('Save was already restored')
                    service._save(tx, prior, {**prior['payload'], 'reversed_by': operation_id},
                                  'file.change_restored', FILE_ACTOR)
                data.update(status='completed', completed_at=now(), error='')
                return service._save(tx, row, data, 'file.change_applied', FILE_ACTOR)
        except (OSError, ValueError, MapCoreConflict) as exc:
            with service.store.transaction(service.project_id) as tx:
                latest = service._record(tx.conn, operation_id)
                if latest['payload']['status'] != 'completed':
                    service._save(tx, latest, {**data, 'status': 'recovery_required', 'error': str(exc)},
                                  'file.recovery_required', FILE_ACTOR)
            raise


def verify_inputs(service, contract):
    """Critical-boundary check; not a timer. Never rewrites a frozen contract."""
    fs = service._filesystem()
    seen = set()
    for ref in contract.get('input_refs', []):
        aid = ref['artifact_id']
        if aid in seen:
            continue
        seen.add(aid)
        record = service.store.get_entity(service.project_id, 'artifact', aid,
                                          revision=ref['artifact_revision'])
        if not record or record['deleted']:
            raise MapCoreConflict('Confirmed input identity is missing; replan before running')
        actual = stamp(fs, ref['path'])
        if not same_content(record['payload'], actual):
            raise MapCoreConflict('Confirmed input changed or is missing: ' + ref['path'])


def raw_input_snapshot(service, contract):
    """Record metadata for concrete raw input paths at launch/exit, not a scan loop.

    Descriptive or glob inputs cannot establish a precise filesystem boundary;
    their safety still relies on explicit Tool Call validation, not this check.
    """
    from backend.services.mapcore.planning_dependencies import relative_path
    fs, result = service._filesystem(), {}
    for item in contract.get('raw_inputs', []):
        path = relative_path(item.get('input', ''))
        if not path or any(c in path for c in '*?[]'):
            continue
        try:
            fs.ordinary_path(path)
        except ValueError:
            continue
        for entry in ordinary_paths(fs, path):
            result[entry] = safe_token(fs, entry)
    return result


def observe_task_folder(service, tx, source, destination, token, key):
    """Relocate only an unambiguously identified, idle task folder. Never merge."""
    from .mapcore_task_files import apply_task_change
    related = []
    tasks = tx.conn.execute(select(db.entities).where(db.entities.c.project_id == service.project_id,
        db.entities.c.entity_type == 'task', db.entities.c.deleted.is_(False),
        db.entities.c.payload['task_root_dir'].as_string() == source)).mappings()
    for task in tasks:
        aid = task['entity_id']
        related.append(aid)
        if source != destination:
            apply_task_change(service, tx, dict(operation_id=key, destination=destination,
                task_change={'kind': 'move', 'action_id': aid, 'tasks': {aid: dict(task)}}))
        else:
            availability = 'present' if token else 'missing'
            if task['payload'].get('file_location_status', 'present') != availability:
                tx.put('task', aid, {**task['payload'], 'file_location_status': availability},
                       expected_revision=task['revision'], actor=FILE_ACTOR,
                       event_type='task.files_changed', operation_id=key, idempotency_key=key + ':task-folder:' + aid,
                       owner_id=task['owner_id'], display_id=task['display_id'], related_task_ids=[aid])
    return related


def ordinary_paths(fs, path=''):
    if studio_path(path):
        return
    try:
        base = fs.ordinary_path(path) if path else fs.root
    except ValueError:
        yield path
        return
    if base.is_symlink():
        return
    if not base.is_dir():
        yield path
        return
    for root, dirs, names in os.walk(base, followlinks=False):
        relative = fs.root.__class__(root).relative_to(fs.root).as_posix()
        if relative != '.':
            yield relative
        dirs[:] = sorted(d for d in dirs if not d.startswith('.') and d not in {'node_modules', '__pycache__'}
                         and not studio_path((fs.root.__class__(root) / d).relative_to(fs.root).as_posix())
                         and not (PurePosixPath(root) / d).name in CONTROL_NAMES
                         and not (fs.root.__class__(root) / d).is_symlink())
        for name in sorted(names):
            if name.startswith('.') or name in CONTROL_NAMES:
                continue
            target = fs.root.__class__(root) / name
            if not target.is_symlink():
                yield target.relative_to(fs.root).as_posix()


def observe(service, paths=None, *, baseline=False):
    """Event/startup/access driven. No timers, model calls, or filesystem writes."""
    fs = service._filesystem()
    with fs.runner_lock('file_observation'):
        with service.store.read_snapshot() as conn:
            old = {r['payload']['path']: r for r in service._rows(conn, 'file_entry')}
            artifacts = service._rows(conn, 'artifact')
            legacy_stamps = {r['key']: r['payload'] for r in conn.execute(select(db.session_state).where(
                db.session_state.c.project_id == service.project_id, db.session_state.c.scope == 'file-stat')).mappings()}
        selected = set(ordinary_paths(fs)) if paths is None else set()
        for path in paths or []:
            selected.update(ordinary_paths(fs, path))
        selected.update(p for p in old if paths is None or any(overlap(p, q) for q in paths))
        selected.update(r['payload']['path'] for r in artifacts
                        if r['payload'].get('availability') not in {'planned', 'trashed'}
                        and not is_plan_output_placeholder(r['payload'])
                        and (paths is None or any(overlap(r['payload']['path'], p) for p in paths)))
        tokens, deferred = {}, []
        for path in selected:
            if studio_path(path):
                continue  # Studio has its own history, not Workspace task evidence.
            # Runtime publication registers its protected .work files too.
            # They are not ordinary watched files: safe_token deliberately
            # rejects them, which must not be interpreted as an external delete.
            if any(p.startswith('.') or p in CONTROL_NAMES for p in PurePosixPath(path).parts):
                continue
            try:
                with service.store.read_snapshot() as conn:
                    assert_files_idle(conn, service.project_id, [path])
                    assert_runtime_idle(service.store, conn, service.project_id, [path])
                tokens[path] = safe_token(fs, path)
            except MapCoreConflict:
                deferred.append(path)
            except ValueError:
                continue  # hidden/control/unsafe paths are never indexed
        # A move requires one unique prior identity, not merely equal names/bytes.
        missing = {p: r for p, r in old.items() if p in tokens and tokens[p] is None and r['payload'].get('stat')}
        new = {p: token for p, token in tokens.items() if token and p not in old}
        moves = {}
        for target, token in new.items():
            matches = [p for p, r in missing.items() if r['payload']['stat'][:2] == token[:2]
                       and r['payload']['stat'][2:4] == token[2:4]]
            destinations = [p for p, t in new.items() if t[:2] == token[:2]]
            if len(matches) == len(destinations) == 1:
                moves[target] = matches[0]
        changed = []
        for path, token in tokens.items():
            if path in moves.values():
                continue
            source = moves.get(path, path)
            previous = old.get(source)
            if previous and previous['payload'].get('stat') == token and source == path:
                continue
            related = [r for r in artifacts if r['payload'].get('path') == source
                       and r['payload'].get('availability') not in {'planned', 'trashed'}
                       and not is_plan_output_placeholder(r['payload'])]
            if not token and not previous and not related:
                continue
            previously_verified = related and all(
                r['payload'].get('availability') == 'available'
                and legacy_stamps.get(r['entity_id']) == [r['revision'], *token]
                for r in related
            ) if token else False
            actual = (related[0]['payload'] if previously_verified else stamp(fs, path)) if token and len(token) == 5 and related else None
            operation = 'external_move' if source != path else 'external_delete' if not token else 'external_modify' if previous or related else 'external_create'
            key = 'mexternal_' + fingerprint([source, path, token, (previous or {}).get('revision', 0)])[:40]
            with service.store.transaction(service.project_id) as tx:
                assert_files_idle(tx.conn, service.project_id, [source, path])
                assert_runtime_idle(service.store, tx.conn, service.project_id, [source, path])
                if safe_token(fs, path) != token:
                    deferred.append(path)
                    continue
                affected = update_artifacts(service, tx, source, path, actual, key) if related else []
                related_tasks = observe_task_folder(service, tx, source, path, token, key)
                index_entry(service, tx, path, token, operation_id=key, existing=previous)
                if not baseline or previous or affected:
                    payload = dict(operation_id=key, operation=operation, title=operation.replace('_', ' ') + ': ' + path,
                                   origin='external', requested_by={'kind': 'system', 'actor_id': 'external-unknown'},
                                   source=source, destination=path if token else '', status='completed',
                                   entry_count=1, bytes=token[2] if token else 0, backup='',
                                   affected_artifact_ids=affected, created_at=now(), completed_at=now(),
                                   related_task_ids=sorted(({r['payload'].get('producer_action_id') for r in related} | set(related_tasks)) - {None}),
                                   before_stat=(previous or {}).get('payload', {}).get('stat'), after_stat=token)
                    service._save(tx, None, payload, 'file.external_observed', FILE_ACTOR)
                    changed.append(key)
        return {'changes': changed, 'deferred': deferred, 'scanned': len(tokens)}
