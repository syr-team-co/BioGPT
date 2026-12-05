"""Task operations coordinate Session + file services; models cannot approve them."""
from __future__ import annotations
from backend.services.session.plan_submission_service import PLAN_SCHEMA
from backend.services.session.task_reference_service import REFERENCE_SOURCES_SCHEMA

PROPOSAL_SCHEMA = {'type': 'object', 'additionalProperties': False, 'properties': {
    'change_summary': {'type': 'string', 'description': 'Briefly explain what changes and what stays unchanged.'},
    'execution_strategy': {'type': 'string', 'enum': ['reuse', 'rebuild'],
        'description': 'reuse: modify using existing results/checkpoints. rebuild: start the calculation from scratch.'},
    'plan': PLAN_SCHEMA,
}, 'required': ['change_summary', 'execution_strategy', 'plan']}

TOOL_SPEC = {'type': 'function', 'function': {
    'name': 'project_tasks',
    'description': (
        'read_plan reads the current task plan and pending proposal. Discuss changes in THIS Chat, '
        'then plan_change saves YOUR complete proposal for an existing task; no other AI is called. '
        'Supply proposal (change_summary, execution_strategy=reuse|rebuild and complete plan), '
        'request and exact target_action_id/expected_target_version. '
        'State the change and unchanged scope concisely; the server computes plan differences. User approval is ONLY on the task card. '
        'regenerate_plan is only for an unexecuted task. Neither operation executes or modifies results. '
        'Merge an interrupted task and its continuation, INCLUDING their physical result folders. '
        'Locate exact task IDs with query_project_map(view=tasks), then read_plan for expected_target_version; '
        'a map entity revision is not a task save version. Specify the user-selected '
        'target and source; never guess based on similar titles. merge produces an approval preview only. '
        'The UI must confirm it. No new analysis card, no rerun, no automatic verified completion. '
        'history/receipt inspect actual results; stop_merge/resume_merge control only the file/task '
        'MERGE operation identified by operation_id, never resume analysis. '
        'undo requests a reversible-change preview. For files alone use project_files; for a normal '
        'new analysis submit the plan with the submit_plan tool; for modifying an existing task use plan_change. '
        'Saving a proposal ends this chat turn. Include Project Map review/flow proposals in the optional metadata arguments.'),
    'parameters': {'type': 'object', 'properties': {
        'operation': {'type': 'string', 'enum': ['read_plan', 'plan_change', 'regenerate_plan', 'merge', 'history', 'receipt', 'stop_merge', 'resume_merge', 'undo']},
        'proposal': PROPOSAL_SCHEMA,
        'reference_sources': REFERENCE_SOURCES_SCHEMA,
        'project_map_review': {'type': 'object'}, 'project_flow_delta': {'type': 'object'},
        'target_action_id': {'type': 'string'}, 'source_action_id': {'type': 'string'},
        'expected_target_version': {'type': 'integer', 'minimum': 1},
        'expected_source_version': {'type': 'integer', 'minimum': 1},
        'reason': {'type': 'string'}, 'request': {'type': 'string'}, 'operation_id': {'type': 'string'},
        'offset': {'type': 'integer', 'minimum': 0},
    }, 'required': ['operation'], 'additionalProperties': False},
}}


def project_tasks(project, *, scope_key, specialist_instance_id, chat_run_id='', chat_session_id='',
                  reference_messages=None, source_request=None, **args):
    from backend.services.files import project_chat_file_service as files
    from backend.services.files import file_change_service as changes
    from backend.services.files import task_merge_service as merges
    files._root(project)
    operation = args.get('operation')
    if operation in {'read_plan', 'plan_change', 'regenerate_plan'}:
        from backend.services.specialist import task_planning_service as planning
        target = str(args.get('target_action_id') or '')
        state, _ = planning.current(project, target)
        if not specialist_instance_id or state.get('specialist_instance_id') != specialist_instance_id:
            raise ValueError('Ask the Specialist assigned to this task to modify it')
        if operation == 'read_plan':
            return {'ok': True, 'task_plan_read_result': True,
                    **planning.chat_context(project, target, specialist_instance_id=specialist_instance_id)}
        if not isinstance(args.get('expected_target_version'), int) or args['expected_target_version'] <= 0:
            raise ValueError('Use the exact expected_target_version from read_plan')
        return planning.submit_proposal(project, target,
            specialist_instance_id=specialist_instance_id, expected_version=args['expected_target_version'],
            proposal=args.get('proposal'), operation='modify' if operation == 'plan_change' else 'regenerate',
            request_text=args.get('request') or args.get('reason') or '', chat_run_id=chat_run_id,
            chat_session_id=chat_session_id,
            chat_scope=scope_key,
            source_request=source_request,
            reference_sources=args.get('reference_sources', []), reference_messages=reference_messages)
    from backend.services.mapcore.binding import require_legacy
    require_legacy(project, "Legacy task/file operation")
    # Keep old persisted calls replayable, but expose unambiguous names to new turns.
    operation = {'stop_merge': 'stop', 'resume_merge': 'resume'}.get(operation, operation)
    if operation == 'merge':
        return merges.propose(project, scope_key=scope_key, specialist_instance_id=specialist_instance_id,
                              chat_run_id=chat_run_id, **{k: args.get(k) for k in (
                                  'target_action_id', 'source_action_id', 'expected_target_version',
                                  'expected_source_version', 'reason')})
    if operation == 'history':
        return {'ok': True, 'operations': files.recent_operations(project, scope_key, int(args.get('offset') or 0))}
    row = files.operation_receipt(project, scope_key, args.get('operation_id') or '')
    if not row.get('task_merge'):
        raise ValueError('This receipt is not a task merge; use project_files')
    if operation == 'receipt':
        return {'ok': True, **files._public(row, int(args.get('offset') or 0))}
    if operation == 'undo':
        return merges.propose_undo(project, row, scope_key, specialist_instance_id, chat_run_id)
    if operation in {'stop', 'resume'}:
        return changes.control(project, scope_key, row['operation_id'], operation)
    raise ValueError('Unsupported task operation; approval is only available in the UI')
