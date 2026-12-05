"""File Manager saves + outside edits on actual temporary project files."""
from io import BytesIO
import pytest
from test_mapcore_files import (store, commands, files, runtime, output, artifact, approve, HUMAN)
from test_mapcore_task_commands import create
from test_mapcore_execution import confirm, claim, start
from backend.services.files.mapcore_content import save_stream, observe, create_folder
from backend.services.mapcore.store import MapCoreConflict


def test_save_backup_restore_without_changing_task(commands, runtime, files):
    service, root = files
    run, path, aid = output(commands, runtime, files)
    original = commands.current(run['action_id'])
    receipt = save_stream(service, path, BytesIO(b'human edit'), actor=HUMAN)
    assert receipt['status'] == 'completed'
    assert (root / receipt['backup']).read_bytes() == b'verified output\n'
    assert (root / path).read_bytes() == b'human edit'
    assert artifact(commands, aid)['payload']['availability'] == 'unavailable'
    assert commands.current(run['action_id']) == original
    assert not observe(service, [path])['changes']
    restore = service.propose(actor=HUMAN, request_id='restore', operation='restore', undo_of=receipt['operation_id'])
    assert restore['status'] == 'preview'
    assert (root / path).read_bytes() == b'human edit'
    approve(service, restore)
    service.execute(restore['operation_id'])
    assert (root / path).read_bytes() == b'verified output\n'
    assert artifact(commands, aid)['payload']['availability'] == 'available'


def test_save_recovery_and_no_overwrite_of_newer_bytes(files, monkeypatch):
    service, root = files
    path = 'inputs/test.txt'
    (root / 'inputs').mkdir()
    (root / path).write_text('before')
    preview = save_stream(service, path, BytesIO(b'after'), actor=HUMAN, execute=False)
    approve(service, preview)
    original = service._save
    def crash(tx, row, data, event, actor):
        if event == 'file.change_applied':
            raise OSError('Simulated SQL commit interruption')
        return original(tx, row, data, event, actor)
    monkeypatch.setattr(service, '_save', crash)
    with pytest.raises(OSError):
        service.execute(preview['operation_id'])
    assert (root / path).read_text() == 'after'
    monkeypatch.setattr(service, '_save', original)
    assert service.execute(preview['operation_id'])['status'] == 'completed'
    pending = save_stream(service, path, BytesIO(b'new'), actor=HUMAN, execute=False)
    approve(service, pending)
    (root / path).write_text('outside change')
    with pytest.raises(MapCoreConflict, match='changed'):
        service.execute(pending['operation_id'])
    assert (root / path).read_text() == 'outside change'


def test_external_edit_move_delete_dedup(commands, runtime, files):
    service, root = files
    _, path, aid = output(commands, runtime, files)
    dest = path.replace('figure.txt', 'renamed.txt')
    (root / path).rename(root / dest)
    observed = observe(service, [path, dest])
    assert len(observed['changes']) == 1
    assert service.receipt(observed['changes'][0])['operation'] == 'external_move'
    assert artifact(commands, aid)['payload']['path'] == dest
    assert artifact(commands, aid)['payload']['availability'] == 'available'
    assert not observe(service, [path, dest])['changes']
    (root / dest).write_text('external edit')
    assert len(observe(service, [dest])['changes']) == 1
    assert artifact(commands, aid)['payload']['availability'] == 'unavailable'
    (root / dest).unlink()
    assert len(observe(service, [dest])['changes']) == 1
    assert not observe(service, [dest])['changes']


def test_protected_inputs_and_unsafe_paths(commands, runtime, files):
    service, root = files
    save_stream(service, 'inputs/x.txt', BytesIO(b'raw'), actor=HUMAN)
    task = create(commands, inputs=['inputs/x.txt'])
    run = confirm(runtime, task)
    claim(runtime, run)
    start(runtime, run)
    with pytest.raises(MapCoreConflict):
        save_stream(service, 'inputs/x.txt', BytesIO(b'edit'), actor=HUMAN)
    assert observe(service, ['inputs/x.txt'])['deferred'] == ['inputs/x.txt']
    for path in ['../escape', '.biolab/state', 'outputs/task_card.json']:
        with pytest.raises(ValueError):
            save_stream(service, path, BytesIO(b'bad'), actor=HUMAN)


def test_new_folder_move_trash_restore_index(files):
    service, root = files
    assert create_folder(service, 'inputs/new', actor=HUMAN)['status'] == 'completed'
    assert not observe(service, ['inputs/new'])['changes']
    save_stream(service, 'inputs/new/x.txt', BytesIO(b'raw'), actor=HUMAN)
    previous = service.propose(actor=HUMAN, request_id='trash', operation='trash', path='inputs/new')
    approve(service, previous)
    service.execute(previous['operation_id'])
    assert not observe(service, ['inputs/new'])['changes']
    restore = service.propose(actor=HUMAN, request_id='restore', operation='restore', undo_of=previous['operation_id'])
    approve(service, restore)
    service.execute(restore['operation_id'])
    assert (root / 'inputs/new/x.txt').read_bytes() == b'raw'
    assert not observe(service, ['inputs/new'])['changes']


def test_external_symlink_invalidates_without_reading_target(commands, runtime, files, tmp_path):
    service, root = files
    _, path, aid = output(commands, runtime, files)
    elsewhere = tmp_path / 'secret'
    elsewhere.write_text('do not read')
    (root / path).unlink()
    (root / path).symlink_to(elsewhere)
    assert len(observe(service, [path])['changes']) == 1
    assert artifact(commands, aid)['payload']['availability'] == 'unavailable'


def test_external_task_folder_move_preserves_plan_and_identity(commands, runtime, files):
    service, root = files
    run, path, aid = output(commands, runtime, files)
    previous = commands.current(run['action_id'])[1]
    source = previous['task_root_dir']
    destination = 'outputs/renamed_task'
    (root / source).rename(root / destination)
    observe(service, [source, destination])
    current = commands.current(run['action_id'])[1]
    assert current['task_root_dir'] == destination
    assert current['status'] == previous['status']
    assert current['plan_version'] == previous['plan_version']
    assert artifact(commands, aid)['payload']['path'] == path.replace(source, destination)


def test_cancel_content_restore_preview(files):
    service, root = files
    saved = save_stream(service, 'notes.txt', BytesIO(b'first'), actor=HUMAN)
    saved = save_stream(service, 'notes.txt', BytesIO(b'second'), actor=HUMAN)
    proposal = service.propose(actor=HUMAN, request_id='restore', operation='restore', undo_of=saved['operation_id'])
    assert service.cancel_unapplied(proposal['operation_id'], actor=HUMAN)['status'] == 'cancelled'
    assert (root / 'notes.txt').read_bytes() == b'second'


def test_directory_artifact_does_not_stall_observation(commands, runtime, files):
    from backend.services.mapcore.events import Actor
    service, root = files
    (root / 'outputs/directory').mkdir(parents=True)
    commands.store.put_entity('p1', 'artifact', 'old-directory',
        {'path': 'outputs/directory', 'availability': 'available', 'producer_action_id': 'legacy'},
        expected_revision=0, actor=Actor('system', 'mapcore-file-service'),
        event_type='artifact.registered', idempotency_key='old-dir')
    result = observe(service, ['outputs/directory'])
    assert result['changes']
    assert not observe(service, ['outputs/directory'])['changes']


def test_recreating_old_name_keeps_moved_file_index(files):
    service, root = files
    save_stream(service, 'first.txt', BytesIO(b'one'), actor=HUMAN)
    (root / 'first.txt').rename(root / 'second.txt')
    observe(service, ['first.txt', 'second.txt'])
    (root / 'first.txt').write_text('two')
    observe(service, ['first.txt'])
    assert not observe(service, ['first.txt', 'second.txt'])['changes']
    with service.store.read_snapshot() as conn:
        entries = {r['payload']['path']: r['payload'] for r in service._rows(conn, 'file_entry')}
    assert entries['first.txt']['availability'] == entries['second.txt']['availability'] == 'present'
