"""Prepared Chat tool adapter; no approval or execution capability for a model.

Gateway supplies project, Specialist, Chat Session and call request identity.
Registration and browser confirmation/runner dispatch await the unified cutover.
"""

from backend.services.mapcore.binding import resolve
from backend.services.mapcore.events import Actor
from backend.services.mapcore.query import HiResQuery


def project_file_changes(
    project_path,
    *,
    specialist_instance_id,
    chat_session_id,
    request_id,
    operation,
    path="",
    destination="",
    operation_id="",
    offset=0,
    action_id="",
    target_action_id="",
    expected_version=None,
    expected_target_version=None,
):
    bound = resolve(project_path)
    if not bound:
        raise ValueError("File-change tool requires a live MapCore binding")
    if not specialist_instance_id or not chat_session_id:
        raise ValueError("Gateway-bound Specialist and Chat Session identities are required")
    files = bound.files()
    if operation in {"task_move", "task_trash", "task_merge"}:
        from backend.services.files.mapcore_task_files import propose_task_change

        return propose_task_change(
            files,
            action_id=action_id,
            operation=operation[5:],
            actor=Actor("specialist", specialist_instance_id, chat_session_id),
            expected_version=expected_version,
            request_id=request_id,
            destination=destination,
            target_action_id=target_action_id,
            expected_target_version=expected_target_version,
        )
    if operation == "history":
        return HiResQuery(bound.store).query(bound.project_id, view="file_changes", offset=offset)
    if operation == "receipt":
        return files.receipt(operation_id)
    if operation in {"move", "trash", "restore"}:
        return files.propose(
            actor=Actor("specialist", specialist_instance_id, chat_session_id),
            request_id=request_id,
            operation=operation,
            path=path,
            destination=destination,
            undo_of=operation_id,
        )
    raise ValueError(
        "File tool can propose move/trash/restore or read history/receipt; never approve or execute"
    )
