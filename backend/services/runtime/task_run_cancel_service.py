"""Complete a durable human Cancel run request only after Runtime exit.

The model never performs cleanup. Reuse the File Service's ownership-checked,
recoverable discard journal; prior published results and the adopted Plan stay.
Retries/crash recovery cannot affect a newer Run or launch an agent again.
"""
from backend.services.mapcore.events import Actor
from backend.services.mapcore.store import MapCoreConflict, fingerprint


def finalize(bound, action_id, run_id):
    row = bound.store.get_entity(bound.project_id, 'execution_run', action_id + ':' + run_id)
    if not row or not row['payload'].get('cancel_requested'):
        return None
    if row['deleted'] and row['payload'].get('outputs_discarded'):
        return {'status': 'awaiting_confirmation', 'cancelled_run_id': run_id}
    action = bound.tasks().current(action_id)[1]
    if action.get('execution_run_id') != run_id:
        raise MapCoreConflict('A newer Run is current; cancellation cannot discard its results')
    if row['payload'].get('runtime_active'):
        return {'status': 'stopping', 'cancelled_run_id': run_id}
    from backend.services.files.task_run_discard import preview, discard, execute
    files = bound.files()
    journal_id = 'mdiscard_' + fingerprint([bound.project_id, action_id, run_id])[:40]
    journal = bound.store.get_entity(bound.project_id, 'file_operation', journal_id)
    if journal:
        result = execute(files, journal_id)
    else:
        proposed = preview(files, action_id, run_id)
        result = discard(files, action_id, run_id,
        actor=Actor('human', row['payload']['cancel_requested_by']), approval_hash=proposed['approval_hash'])
    return {'status': 'awaiting_confirmation', 'cancelled_run_id': run_id, 'file_operation': result}
