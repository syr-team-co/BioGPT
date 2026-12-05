"""UI approvals for small project file operations; never creates task cards."""
from flask import Blueprint, jsonify, request

from backend.services.files import project_chat_file_service as files

project_chat_files_bp = Blueprint('project_chat_files', __name__, url_prefix='/api/worker/chat/file-operations')


def _scope():
    from backend.routes.worker_routes import _normalize_execution_session_folder
    from backend.routes.file_routes import _project_tree_target
    data = request.args.to_dict() if request.method == 'GET' else request.get_json(silent=True) or {}
    project = _normalize_execution_session_folder(str(data.get('project_path') or ''))
    if not project:
        raise ValueError('Project is required')
    project = str(_project_tree_target(project)[0])
    scope = str(data.get('scope_key') or '')
    if scope != 'project' and not scope.startswith(('worker:', 'roster:')):
        raise ValueError('A project Specialist chat scope is required')
    return project, scope, data


@project_chat_files_bp.errorhandler(ValueError)
@project_chat_files_bp.errorhandler(OSError)
def invalid(exc):
    return jsonify({'code': 409, 'msg': str(exc)}), 409


@project_chat_files_bp.route('', methods=['GET'])
def recent():
    project, scope, data = _scope()
    return jsonify({'code': 200, 'data': files.recent_operations(project, scope, max(0, int(data.get('offset') or 0)))})


@project_chat_files_bp.route('', methods=['POST'])
def propose():
    project, scope, data = _scope()
    if data.get('entrypoint') == 'project_tree':
        if data.get('operation') != 'trash':
            raise ValueError('The file tree currently supports recycling only.')
        files.assert_tree_trash_allowed(project, str(data.get('path') or ''))
    result = files.project_files(project, scope_key=scope, specialist_instance_id='user',
        **{k: data[k] for k in ('operation', 'path', 'destination', 'operation_id') if k in data})
    return jsonify({'code': 200, 'data': result})


@project_chat_files_bp.route('/<operation_id>', methods=['GET'])
def receipt(operation_id):
    project, scope, data = _scope()
    row = files.operation_receipt(project, scope, operation_id)
    return jsonify({'code': 200, 'data': files._public(row, max(0, int(data.get('offset') or 0)))})


@project_chat_files_bp.route('/<operation_id>/control', methods=['POST'])
def control(operation_id):
    from backend.services.files.file_change_service import control as change_control
    project, scope, data = _scope()
    result = change_control(project, scope, operation_id, data.get('operation'))
    return jsonify({'code': 200, 'data': result})


@project_chat_files_bp.route('/<operation_id>/decision', methods=['POST'])
def decision(operation_id):
    project, scope, data = _scope()
    if data.get('decision') not in {'approve', 'reject'}:
        raise ValueError('Choose approve or reject')
    result = files.decide(project, scope, operation_id, approve=data['decision'] == 'approve')
    _project_changed(project, result)
    return jsonify({'code': 200, 'data': result})


def _project_changed(project, result):
    from backend.routes.worker_routes import _project_execution_action_to_plan
    from backend.services.biolab.worker.worker_execution_session_service import get_execution_session
    for session_id in (result.get('result') or {}).get('affected_session_ids') or []:
        _project_execution_action_to_plan(project, get_execution_session(project, session_id))


@project_chat_files_bp.route('/<operation_id>/restore', methods=['POST'])
def restore(operation_id):
    project, scope, _ = _scope()
    result = files.restore(project, scope, operation_id)
    _project_changed(project, result)
    return jsonify({'code': 200, 'data': result})
