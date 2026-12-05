"""Locate File Manager paths in live MapCore projects without legacy fallback."""
from pathlib import Path
from backend.services.mapcore.binding import resolve, is_marked
from backend.services.mapcore.events import Actor
from .mapcore_content import save_stream, observe
from .mapcore_filesystem import FileLockBusy


def locate(path):
    # Do not resolve symlinks before finding the project; ordinary_path must see
    # and reject every symlink, including a file-manager target under a link.
    target = Path(path).absolute()
    # is_marked resolves its candidate; reject traversal first so a candidate
    # such as project/raw/.. cannot hide the unsafe prefix from ordinary_path.
    if '..' in target.parts:
        raise ValueError('File path must not contain traversal')
    for parent in (target, *target.parents):
        if is_marked(parent):
            bound = resolve(parent)
            relative = target.relative_to(parent).as_posix()
            bound.files()._filesystem().ordinary_path(relative)
            return bound, relative
    return None


def save(path, stream, *, expected_sha=None):
    found = locate(path)
    if not found:
        return None
    bound, relative = found
    return save_stream(bound.files(), relative, stream, actor=Actor('human', 'user'), expected_sha=expected_sha)


def inspect(path):
    found = locate(path)
    if found:
        bound, relative = found
        return observe(bound.files(), [relative])
    return None


def inspect_for_read(path):
    """Validate reads without making indexing-lock contention a read failure.

    Only indexing-lock acquisition may be deferred. Path validation, real I/O
    errors and SQL conflicts still fail closed. The existing durable watcher
    inbox retries this exact path; no filesystem polling is introduced.
    Writes continue to use the strict gateway and their existing leases.
    """
    found = locate(path)
    if not found:
        return None
    bound, relative = found
    try:
        return observe(bound.files(), [relative])
    except FileLockBusy as exc:
        if exc.operation_id != 'file_observation':
            raise
        from .mapcore_watch import enqueue
        enqueue(bound, [relative], origin='preview')
        return {'changes': [], 'deferred': [relative], 'scanned': 0}


def change(path, *, operation, destination=''):
    import uuid
    from .mapcore_task_files import propose_task_change
    found = locate(path)
    if not found:
        return None
    bound, relative = found
    service, actor = bound.files(), Actor('human', 'user')
    with bound.store.read_snapshot() as conn:
        task = next((r for r in service._rows(conn, 'task') if r['payload'].get('task_root_dir') == relative), None)
    if task:
        current = bound.tasks().current(task['entity_id'])[1]
        preview = propose_task_change(service, action_id=task['entity_id'], operation=operation,
                    actor=actor, expected_version=current['version'], request_id=uuid.uuid4().hex,
                    destination=destination)
    else:
        preview = service.propose(actor=actor, request_id=uuid.uuid4().hex,
                                  operation=operation, path=relative, destination=destination)
    service.approve(preview['operation_id'], actor=actor, expected_revision=preview['revision'], plan_hash=preview['plan_hash'])
    return service.execute(preview['operation_id'])


def mkdir(path):
    from .mapcore_content import create_folder
    found = locate(path)
    if found:
        bound, relative = found
        return create_folder(bound.files(), relative, actor=Actor('human', 'user'))
    return None
