"""Human-only version/plan rollback using File Service's recoverable journal.

Plan/Run receipts stay immutable for audit. Normal history hides discarded runs.
Publication journals, not directory names or model guesses, define file ownership.
"""
from copy import deepcopy
from sqlalchemy import select

from backend.services.mapcore import schema as db
from backend.services.mapcore.file_leases import assert_files_idle, assert_runtime_idle
from backend.services.mapcore.planning_dependencies import sync_links
from backend.services.mapcore.store import MapCoreConflict, fingerprint, now
from .task_run_discard import ACTOR, TERMINAL, _check, _ready_plan, apply_file_moves
from .task_unit_publication import stamp, same


def _state(service, conn, aid, mode):
    service.tasks._live(conn)
    task = service.tasks._record(conn, aid)
    action = task['payload']
    if action.get('runtime_active'):
        raise MapCoreConflict('Stop the run and wait for Runtime exit before discarding')
    if mode == 'plan':
        if action.get('status') != 'awaiting_confirmation' or action.get('execution_run_id'):
            raise MapCoreConflict('Discard the unfinished Run before discarding its Plan')
    elif mode not in {'version', 'results'} or action.get('status') not in {'completed', 'failed', 'needs_attention'}:
        raise MapCoreConflict('Only a finished version can be discarded')
    edition = int(action.get('delivery_version') or 1)
    runs = [r for r in service._rows(conn, 'execution_run') if r['payload'].get('action_id') == aid]
    targets, prior = [], []
    for row in runs:
        run = row['payload']
        contract = service.store._entity(conn, service.project_id, 'execution_contract', row['entity_id'])
        value = (contract or {}).get('payload') or run
        version = int(value.get('delivery_version') or run.get('delivery_version') or 1)
        if mode == 'plan':
            if run.get('runtime_active') or run.get('status') not in TERMINAL:
                raise MapCoreConflict('A run in this task is still active')
            if not run.get('outputs_discarded'):
                prior.append((row, value))
            continue
        if version == edition:
            if run.get('runtime_active') or run.get('status') not in TERMINAL:
                raise MapCoreConflict('A run in this version is still active')
            targets.append((row, value))
        elif version < edition and not run.get('outputs_discarded') and run.get('status') in TERMINAL:
            prior.append((row, value))
    prior.sort(key=lambda pair: (int(pair[1].get('delivery_version') or 1), pair[0]['payload'].get('started_at') or '', pair[0]['updated_at']), reverse=True)
    fallback = prior[0] if prior else None
    targets.sort(key=lambda pair: (pair[0]['payload'].get('started_at') or '', pair[0]['updated_at']), reverse=True)
    return task, targets, fallback


def _restored_action(service, conn, task, fallback, *, keep_plan=False):
    current = task['payload']
    if keep_plan or not fallback:
        value = deepcopy(current)
        _ready_plan(value, current.get('execution_run_id'), {})
        value.pop('last_completed', None)
        if not current.get('publication'):
            value['output_dir'] = current.get('output_dir') or value['task_root_dir']
        value['planning_run_id'] = None
        return value
    row, contract = fallback
    rid = row['payload']['execution_run_id']
    snapshots = conn.execute(select(db.versions.c.payload).where(
        db.versions.c.project_id == service.project_id, db.versions.c.entity_type == 'task',
        db.versions.c.entity_id == task['entity_id'],
        db.versions.c.payload['execution_run_id'].as_string() == rid,
    ).order_by(db.versions.c.revision.desc())).scalars()
    previous = next((v for v in snapshots if v.get('status') in TERMINAL), None)
    if not previous:
        raise MapCoreConflict('Previous task snapshot is missing; cannot safely restore its Plan')
    value = deepcopy(previous)
    # Identity/location changes are not undone with an analysis version.
    for key in ('task_no', 'task_root_dir', 'location_aliases', 'specialist_instance_id', 'execution_session_id'):
        if key in current:
            value[key] = deepcopy(current[key])
    value.update(version=int(current.get('version') or 1) + 1, runtime_active=False,
                 planning_run_id=None, updated_at=now())
    return value


def preview(service, aid, *, mode):
    fs = service._filesystem()
    with service.store.read_snapshot() as conn:
        task, targets, fallback = _state(service, conn, aid, mode)
        root = task['payload']['task_root_dir']
        assert_files_idle(conn, service.project_id, [root])
        assert_runtime_idle(service.store, conn, service.project_id, [root])
        restored = _restored_action(service, conn, task, fallback, keep_plan=mode == 'results')
        task_withdrawn = mode == 'plan' and fallback is None
        if task_withdrawn:
            restored.update(status='rejected', plan_rejected=True)
        journals = {r['entity_id']: r['payload'] for r in service._rows(conn, 'file_operation')}
        other_runs = [r for r in service._rows(conn, 'execution_run') if r['entity_id'] not in {r['entity_id'] for r, _ in targets}]
    key = 'mversiontrash_' + fingerprint([service.project_id, aid, task['revision'], mode])[:36]
    trash = '.biolab/mapcore/trash/' + key
    # Simulate publication reversal in memory. Several attempts may overwrite
    # the same path; collapse the chain into one move per physical source.
    virtual, removed = {}, {}
    def read(path):
        if path not in virtual:
            token = stamp(fs, path)
            virtual[path] = (path, token) if token else None
        return virtual[path]
    def retire(path):
        item = read(path)
        if item:
            removed[item[0]] = item[1]
            virtual[path] = None
    for row, contract in targets:
        run = row['payload']
        if run.get('outputs_discarded'):
            continue
        if run.get('publication_completed'):
            journal = journals.get(run.get('publication_operation_id'))
            if not journal or journal['status'] != 'completed':
                raise MapCoreConflict('Publication history is required to discard this version safely')
            for entry in journal['entries']:
                path = entry['destination']
                if not path.startswith(root + '/'):
                    raise MapCoreConflict('Task folder moved after publication; reconcile file history first')
                current = read(path)
                if entry['after']:
                    if not current or not same(current[1], entry['after']):
                        raise MapCoreConflict('Published result changed; refusing to discard newer bytes: ' + path)
                    retire(path)
                elif current:
                    raise MapCoreConflict('A removed result was recreated: ' + path)
                if entry['before']:
                    backup = read(entry['backup'])
                    if not backup or not same(backup[1], entry['before']):
                        raise MapCoreConflict('Prior result backup changed or is missing')
                    virtual[path], virtual[entry['backup']] = backup, None
        working = str(contract.get('output_dir') or run.get('output_dir') or '')
        if not working.startswith(root + '/'):
            raise MapCoreConflict('This legacy Run has no isolated output directory; select exact files in File Manager')
        if any((r['payload'].get('output_dir') or '') == working or
               (r['payload'].get('output_dir') or '').startswith(working + '/') for r in other_runs):
            raise MapCoreConflict('Run directory overlaps retained execution outputs')
        if fs.path(working, internal=True).exists():
            for item in fs.manifest(working, internal=True, controls=True):
                if not item['directory']:
                    retire(working + '/' + item['name'])
    moves = [{'source': src, 'destination': trash + '/files/' + src[len(root) + 1:],
              'stamp': token, 'kind': 'removed'} for src, token in removed.items()]
    moves += [{'source': item[0], 'destination': path, 'stamp': item[1], 'kind': 'restored'}
              for path, item in virtual.items() if item and item[0] != path]
    if any(fs.path(m['destination'], internal=True).exists() for m in moves if m['kind'] == 'removed'):
        raise MapCoreConflict('Discard archive already exists')
    # Never retire an unrelated run nested inside a legacy output directory.
    target_ids = {r['payload']['execution_run_id'] for r, _ in targets}
    with service.store.read_snapshot() as conn:
        for row in service._rows(conn, 'artifact'):
            p = row['payload']
            if (p.get('path') in removed and p.get('producer_execution_run_id')
                    and p.get('producer_execution_run_id') not in target_ids):
                # Backups restored and then superseded within this same edition
                # must also belong to this edition, never an earlier one.
                raise MapCoreConflict('A result belongs to another run; refusing to discard shared files')
    snapshot = {'action_id': aid, 'mode': mode, 'task_revision': task['revision'],
                'source': root, 'destination': trash, 'operation_id': key, 'moves': moves,
                'targets': {r['entity_id']: r['revision'] for r, _ in targets},
                'restored_action': restored, 'delivery_version': task['payload'].get('delivery_version', 1)}
    if task_withdrawn:
        snapshot['task_withdrawn'] = True
    # Timestamps are generated on commit, not in the human approval fingerprint.
    snapshot['restored_action'].pop('updated_at', None)
    return {'snapshot': snapshot, 'approval_hash': fingerprint(snapshot),
            'file_count': len(removed), 'run_count': len(targets),
            'restore_count': sum(m['kind'] == 'restored' for m in moves),
            'fallback_version': restored.get('delivery_version') if fallback and mode != 'results' else None,
            'plan_version': restored.get('delivery_version'), 'task_withdrawn': task_withdrawn}


def discard(service, aid, *, mode, actor, approval_hash):
    if actor.kind != 'human':
        raise ValueError('Only a human may discard a version or plan')
    with service.store.read_snapshot() as conn:
        existing = next((r for r in service._rows(conn, 'file_operation')
                         if r['payload'].get('plan_hash') == approval_hash
                         and r['payload'].get('action_id') == aid
                         and r['payload'].get('operation') == 'discard_' + mode), None)
    if existing:
        return execute(service, existing['entity_id'])
    proposed = preview(service, aid, mode=mode)
    if proposed['approval_hash'] != approval_hash:
        raise MapCoreConflict('Task or files changed; review a fresh discard preview')
    p = proposed['snapshot']
    with service.store.transaction(service.project_id) as tx:
        task, _, _ = _state(service, tx.conn, aid, mode)
        if task['revision'] != p['task_revision']:
            raise MapCoreConflict('Task changed during discard approval')
        assert_files_idle(tx.conn, service.project_id, [p['source']])
        assert_runtime_idle(service.store, tx.conn, service.project_id, [p['source']])
        service._save(tx, None, {**p, 'operation': 'discard_' + mode, 'status': 'ready',
            'plan_hash': approval_hash, 'entry_count': len(p['moves']),
            'bytes': sum(m['stamp']['bytes'] for m in p['moves']), 'owner_id': task['owner_id'],
            'related_task_ids': [aid], 'origin': 'task_version_control',
            'requested_by': actor.actor_id, 'created_at': now()}, 'file.change_approved', actor)
    return execute(service, p['operation_id'])


def execute(service, key):
    fs = service._filesystem()
    with fs.runner_lock(key):
        with service.store.read_snapshot() as conn:
            row = service._record(conn, key)
            p = deepcopy(row['payload'])
        if p['status'] == 'completed':
            return service._receipt(row)
        try:
            with service.store.read_snapshot() as conn:
                task, _, _ = _state(service, conn, p['action_id'], p['mode'])
                if task['revision'] != p['task_revision']:
                    raise MapCoreConflict('Task changed; discard recovery cannot change newer work')
                assert_runtime_idle(service.store, conn, service.project_id, [p['source']])
            _check(fs, p['moves'])
            indexes = ({m['source']: m for m in p['moves']}, {m['destination']: m for m in p['moves']})
            for move in p['moves']:
                _check(fs, p['moves'], focus=[move], indexes=indexes)
                if not same(stamp(fs, move['destination']), move['stamp']):
                    fs.move_no_replace(move['source'], move['destination'])
            _check(fs, p['moves'])
            return _commit(service, fs, p)
        except Exception as exc:
            with service.store.transaction(service.project_id) as tx:
                row = service._record(tx.conn, key)
                service._save(tx, row, {**row['payload'], 'status': 'recovery_required', 'error': str(exc)[:2000]},
                              'file.recovery_required', ACTOR)
            raise


def _commit(service, fs, p):
    aid, op = p['action_id'], p['operation_id']
    with service.store.transaction(service.project_id) as tx:
        task, _, _ = _state(service, tx.conn, aid, p['mode'])
        if task['revision'] != p['task_revision']:
            raise MapCoreConflict('Task changed during discard')
        for key, revision in p['targets'].items():
            row = service.store._entity(tx.conn, service.project_id, 'execution_run', key)
            if row['revision'] != revision:
                raise MapCoreConflict('Run changed during discard')
        moved, current, ids = apply_file_moves(service, fs, tx, p, task)
        for key in p['targets']:
            row = service.store._entity(tx.conn, service.project_id, 'execution_run', key)
            tx.put('execution_run', key, {**row['payload'], 'outputs_discarded': True,
                'discard_operation_id': op}, expected_revision=row['revision'], deleted=True, actor=ACTOR,
                event_type='execution.recorded', operation_id=op, idempotency_key=op + ':' + key,
                owner_id=row['owner_id'], related_task_ids=[aid])
        value = deepcopy(p['restored_action'])
        value.update(current_result_files=current, output_files=current, current_result_artifact_ids=ids, updated_at=now())
        value['planning_run_id'] = None
        if p.get('task_withdrawn'):
            # No retained result exists to display. Archive the live card, not
            # its files. The Plan revision and Run/audit records remain intact.
            value['discard_operation_id'] = op
            tx.put('task', aid, value, expected_revision=task['revision'], deleted=True,
                actor=ACTOR, event_type='task.plan_discarded', operation_id=op,
                idempotency_key=op + ':task', owner_id=task['owner_id'],
                display_id=task['display_id'], related_task_ids=[aid])
            for artifact in service._rows(tx.conn, 'artifact'):
                data = artifact['payload']
                if data.get('producer_action_id') == aid and data.get('availability') == 'planned':
                    tx.put('artifact', artifact['entity_id'], {**data, 'availability': 'withdrawn'},
                        expected_revision=artifact['revision'], deleted=True, actor=ACTOR,
                        event_type='artifact.plan_superseded', operation_id=op,
                        idempotency_key=op + ':withdraw-output:' + artifact['entity_id'],
                        owner_id=artifact['owner_id'], related_task_ids=[aid])
        else:
            service.tasks._put_task(tx, task, value, actor=ACTOR, operation=op,
                event={'version': 'task.version_discarded', 'plan': 'task.plan_discarded',
                       'results': 'task.results_rejected'}[p['mode']])
            sync_links(tx, value, value.get('input_refs', []), initial=False, actor=ACTOR, operation_id=op)
            state, _ = service.tasks._view(tx.conn, service.tasks._record(tx.conn, aid))
            service.tasks._publish_outputs(tx, value, state['plan'], actor=ACTOR, operation=op)
        row = service._record(tx.conn, op)
        return service._save(tx, row, {**p, 'status': 'completed', 'finished_at': now(), 'error': '',
            'affected_artifact_ids': list(moved),
            'file_changes': [{'kind': m['kind'], 'path': m['source'], 'destination': m['destination']} for m in p['moves']]},
            'file.change_applied', ACTOR)
