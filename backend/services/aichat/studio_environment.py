"""Studio-only environment ledger and explicit, recoverable image saves.

Never writes a Project Specialist Profile, instance, Task Unit or artifact.
"""
import json
import time
import uuid
from pathlib import Path
from . import studio_runtime as runtime
from backend.services.specialist.runtime_environment_service import changed_packages


def ledger_path(task):
    directory = Path(task['state_dir']) / 'environments'
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (task['id'] + '.json')


def load(task):
    path = ledger_path(task)
    return json.loads(path.read_text()) if path.exists() else {}


def write(task, value):
    path = ledger_path(task)
    temporary = path.with_suffix('.' + uuid.uuid4().hex + '.tmp')
    temporary.write_text(json.dumps(value), encoding='utf-8')
    temporary.replace(path)


def begin(task, container, facts):
    current = runtime.inventory(container)
    ledger = load(task)
    if not ledger:
        ledger = {'baseline': current, 'source_image_id': task.get('source_image_id')}
    ledger.update(current=current, tools=facts['tools'])
    if facts.get('preparation'):
        ledger['preparation'] = facts['preparation']
    write(task, ledger)
    return current


def finish(task, container, before):
    current = runtime.inventory(container)
    ledger = load(task)
    recent = changed_packages(before, current)
    failures = runtime.verify_packages(container, recent, current)
    changes = changed_packages(ledger.get('baseline', before), current)
    ledger.update(current=current, verification_failures=failures, changes=changes)
    write(task, ledger)
    return {'modified': bool(changes or ledger.get('preparation')), 'changes': changes,
            'preparation': ledger.get('preparation', ''), 'verification_failures': failures,
            'verified': not failures, 'tools': ledger.get('tools', {}), 'checked_at': time.time()}


def save(task, mode, *, expected_source_id=None):
    if mode not in {'save_as', 'overwrite'}:
        raise ValueError('Choose save_as or overwrite')
    ledger = load(task)
    if not ledger.get('current') or not task.get('environment', {}).get('verified'):
        raise ValueError('Verify the Studio environment before saving its image')
    client = runtime.ContainerManager._get_client()
    if client is None:
        raise RuntimeError('Docker is not available')
    try:
        container = client.containers.get(runtime.container_name(task))
    except Exception as exc:
        if runtime.runtime._is_not_found(exc):
            raise ValueError('The Studio container no longer exists; run a turn before saving its environment') from exc
        raise
    container.reload()
    if container.status == 'running':
        raise ValueError('Stop the Studio turn before saving the environment')
    if container.attrs.get('Config', {}).get('Labels', {}).get('biolab.studio.task') != task['id']:
        raise ValueError('Container does not belong to this Studio task')
    source_id = task.get('source_image_id') or ledger.get('source_image_id') or container.attrs['Image']
    original = client.images.get(source_id)
    target = 'biolab_studio_saved_' + task['id'] + ':' + uuid.uuid4().hex[:12]
    source_ref = task.get('image', '')
    if mode == 'overwrite':
        if not source_ref or '@' in source_ref or source_ref.startswith('sha256:'):
            raise ValueError('This environment has no mutable source image tag; use Save as new image')
        if expected_source_id != source_id or client.images.get(source_ref).id != source_id:
            raise ValueError('The source image changed. Use Save as new image to preserve both environments')
    config = original.attrs['Config']
    # Drop Studio mount paths, proxy settings, command and management labels.
    # Bind-mounted project/results/history are never included in Docker commit.
    image = container.commit(repository=target.split(':')[0], tag=target.split(':')[1],
        message='Explicit Studio environment save', conf={
            'Env': config.get('Env') or [], 'Cmd': config.get('Cmd'),
            'Entrypoint': config.get('Entrypoint'), 'User': config.get('User', ''),
            'WorkingDir': config.get('WorkingDir', ''), 'Labels': config.get('Labels') or {},
            'Volumes': config.get('Volumes') or {}, 'ExposedPorts': config.get('ExposedPorts') or {}})
    backup = None
    if mode == 'overwrite':
        # Check again after potentially expensive commit. Never overwrite a
        # concurrent Specialist save with a stale Studio environment.
        if client.images.get(source_ref).id != source_id:
            raise ValueError('Source image changed during save; isolated snapshot retained at ' + target)
        backup = 'biolab_studio_backup_' + task['id'] + ':' + uuid.uuid4().hex[:12]
        if not original.tag(backup):
            raise RuntimeError('Unable to back up the original image; source was not overwritten')
        if not image.tag(source_ref):
            raise RuntimeError('Unable to update the source image; backup retained at ' + backup)
    ledger.update(baseline=ledger['current'], changes=[], preparation='')
    write(task, ledger)
    return {'mode': mode, 'image': source_ref if mode == 'overwrite' else target,
            'snapshot_image': target, 'image_id': image.id, 'backup_image': backup,
            'previous_image_id': source_id, 'saved_at': time.time()}
