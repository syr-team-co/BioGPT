"""Studio API intentionally does not dispatch Workspace mutations."""
import logging
import os
from flask import Blueprint, jsonify, request, send_file
from werkzeug.exceptions import HTTPException

from backend.services.files.project_collections import with_project_collections
from backend.services.files.studio_files import studio_files, list_files, open_read
from backend.services.aichat import studio_service

studio_bp = Blueprint("studio", __name__, url_prefix="/api/studio")


@studio_bp.errorhandler(ValueError)
def bad_request(exc):
    return jsonify({"error": str(exc)}), 400


@studio_bp.errorhandler(KeyError)
@studio_bp.errorhandler(FileNotFoundError)
def not_found(exc):
    return jsonify({"error": str(exc)}), 404


@studio_bp.errorhandler(RuntimeError)
def unavailable(exc):
    return jsonify({"error": str(exc)}), 503


@studio_bp.errorhandler(Exception)
def unexpected(exc):
    # The page reads every reply as JSON; an HTML error page would only show a parse error.
    if isinstance(exc, HTTPException):
        return jsonify({"error": exc.description}), exc.code
    logging.getLogger(__name__).exception("Studio request failed")
    return jsonify({"error": "Studio request failed: %s: %s" % (type(exc).__name__, str(exc)[:300])}), 500


@studio_bp.get("/projects")
def projects():
    rows = studio_files.projects(fresh=request.args.get("refresh") == "1")
    return jsonify(with_project_collections(rows, studio_files.files_root))


@studio_bp.get("/projects/<project_id>/files")
def project_files(project_id):
    project = studio_files.project(project_id)
    return jsonify(list_files(project["data_path"], request.args.get("path", "")))


@studio_bp.get("/projects/<project_id>/environments")
def environments(project_id):
    rows = [{"id": i.instance_id, "name": str(i.specialist_name or i.instance_id),
                     "image": str(i.environment_version_id or "")}
                    for i in studio_files.instances(project_id)]
    rows += [{'id': 'studio:' + t['id'], 'name': t['display_id'] + ' · Saved Studio environment',
              'image': t['saved_environments'][-1]['snapshot_image']}
             for t in studio_files.tasks(project_id) if t.get('saved_environments')]
    return jsonify(rows)


@studio_bp.route("/projects/<project_id>/tasks", methods=["GET", "POST"])
def tasks(project_id):
    if request.method == "POST":
        data = request.get_json() or {}
        task = studio_files.create(project_id, data.get("title"), str(data.get("source") or ""), str(data.get("instance_id") or ""))
        return jsonify(task), 201
    return jsonify([{**{k: t[k] for k in ("id", "display_id", "title", "folder", "source", "created_at")},
                     'status': studio_service.display_status(t)}
                    for t in studio_files.tasks(project_id)])


@studio_bp.route("/tasks/<task_id>", methods=["GET", "DELETE"])
def task(task_id):
    if request.method == "DELETE":
        return jsonify(studio_service.delete_task(task_id))
    return jsonify(studio_service.task_view(task_id, compact=request.args.get("compact") == "1"))


@studio_bp.post("/tasks/<task_id>/messages")
def message(task_id):
    data = request.get_json() or {}
    return jsonify(studio_service.start_turn(task_id, str(data.get("message") or ""), data.get("annotation"))), 202


@studio_bp.post("/tasks/<task_id>/stop")
def stop(task_id):
    return jsonify(studio_service.stop_turn(task_id))


@studio_bp.post('/tasks/<task_id>/environment/save')
def save_environment(task_id):
    data = request.get_json() or {}
    if data.get('mode') == 'overwrite' and data.get('confirmed') is not True:
        raise ValueError('Confirm backing up and overwriting the source image')
    return jsonify(studio_service.save_environment(task_id, data.get('mode'), data.get('expected_source_id')))


@studio_bp.post("/tasks/<task_id>/restore")
def restore(task_id):
    return jsonify(studio_service.restore_turn(task_id, str((request.get_json() or {}).get("turn_id") or "")))


@studio_bp.post("/tasks/<task_id>/preview")
def preview(task_id):
    data = request.get_json() or {}
    return jsonify(studio_service.render_preview(studio_files.get(task_id), str(data.get("path") or ""), data.get("page", 1)))


@studio_bp.get("/tasks/<task_id>/file")
def file(task_id):
    task = studio_files.get(task_id)
    path, scope = studio_service.resolve_file(task, request.args.get("path", ""))
    if not path.is_file():
        raise ValueError("Choose a file")
    download = request.args.get("download") == "1"
    # Never execute HTML/SVG supplied by a model in the application's origin.
    root = task["data_path"] if scope == "project" else task["root"]
    with open_read(root, path.relative_to(root).as_posix()) as source:
        stream = os.fdopen(os.dup(source.fileno()), 'rb')
    try:
        response = send_file(stream, download_name=path.name,
            as_attachment=download or path.suffix.lower() not in {".pdf", ".png", ".jpg", ".jpeg"}, conditional=False)
    except BaseException:
        stream.close()
        raise
    response.call_on_close(stream.close)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Security-Policy"] = "sandbox; default-src 'none'"
    response.headers["Cache-Control"] = "no-store"
    return response
