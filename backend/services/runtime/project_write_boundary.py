"""Server-selected write roots for the Specialist project Tool Call runtime."""
import base64
import json
import shlex
from pathlib import Path


def command_wrapper(command, writable):
    launcher = Path(__file__).resolve().parents[2] / 'tools/project_write_sandbox.py'
    code = base64.b64encode(command.encode()).decode()
    roots = base64.b64encode(json.dumps(writable).encode()).decode()
    source = launcher.read_text(encoding='utf-8')
    return f'python3 -c {shlex.quote(source)} {code} {roots}'


def runtime_roots(project, gateway, instance_id):
    from backend.services.mapcore.binding import resolve
    bound = resolve(project)
    if bound:
        from backend.services.runtime.mapcore_execution_bridge import MapCoreExecutionBridge, RuntimeClaim
        claim = gateway.get('_mapcore_runtime_claim')
        if not isinstance(claim, RuntimeClaim):
            raise ValueError('Private MapCore runtime authorization is required')
        contract = MapCoreExecutionBridge(project, claim).frozen_contract()
        if contract['specialist_instance_id'] != instance_id:
            raise ValueError('Execution contract belongs to another Specialist')
        return ['/workspace/project_data/' + contract['output_dir']]
    from backend.services.biolab.worker.worker_execution_session_service import get_execution_session, get_execution_action
    from backend.services.biolab.task_output_layout_service import runtime_task_action
    from backend.services.files.task_bundle_service import safe_path, BUSY
    from backend.services.files.file_location_service import assert_contract_locations
    action_id, session_id = gateway.get('execution_action_id'), gateway.get('execution_session_id')
    if not action_id or not session_id:
        return []
    session = get_execution_session(project, session_id) or {}
    action = get_execution_action(project, session_id, action_id) or {}
    if session.get('specialist_instance_id') != instance_id or action.get('status') not in BUSY:
        raise ValueError('No active execution authorization for this Specialist')
    if gateway.get('execution_run_id') != action.get('execution_run_id'):
        raise ValueError('Runtime belongs to a different execution attempt')
    assert_contract_locations(project, action)
    path = runtime_task_action(action).get('output_dir', '')
    safe_path(project, path, internal=True)
    if not path.startswith('outputs/') or path in {'outputs', 'outputs/.staging'}:
        raise ValueError('Current action must have its own output directory')
    return ['/workspace/project_data/' + path]
