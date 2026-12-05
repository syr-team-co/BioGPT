from __future__ import annotations


def register_blueprints(app) -> None:
    # Keep imports local to avoid import cycles during app initialization.
    from backend.routes.aichat_routes import aichat_bp
    from backend.routes.studio_routes import studio_bp
    from backend.routes.biomanager_routes import biomanager_bp
    from backend.routes.chat_routes import chat_bp
    from backend.routes.file_routes import files_bp
    from backend.routes.gateway_routes import gateway_bp
    from backend.routes.mapcore_routes import mapcore_bp
    from backend.routes.observer_routes import observer_bp
    from backend.routes.pdf_workflow_routes import pdf_workflow_bp
    from backend.routes.project_routes import project_bp
    from backend.routes.project_flow_routes import project_flow_bp
    from backend.routes.runtime_routes import runtime_bp
    from backend.routes.session_routes import session_bp
    from backend.routes.specialist_routes import specialist_bp
    from backend.routes.system_routes import system_bp
    from backend.routes.worker_routes import worker_bp
    from backend.routes.workflow_routes import workflow_bp
    from backend.routes.workflow_runtime_routes import workflow_runtime_bp
    from backend.routes.workspace_routes import workspace_bp
    from backend.routes.task_bundle_routes import task_bundle_bp
    from backend.routes.project_chat_file_routes import project_chat_files_bp

    app.register_blueprint(biomanager_bp)
    app.register_blueprint(worker_bp)
    app.register_blueprint(project_flow_bp)
    app.register_blueprint(project_bp)
    app.register_blueprint(specialist_bp)
    app.register_blueprint(gateway_bp)
    app.register_blueprint(mapcore_bp)
    app.register_blueprint(observer_bp)
    app.register_blueprint(session_bp)
    app.register_blueprint(runtime_bp)
    app.register_blueprint(files_bp)
    app.register_blueprint(workflow_bp)
    app.register_blueprint(workflow_runtime_bp)
    app.register_blueprint(chat_bp)
    app.register_blueprint(system_bp)
    app.register_blueprint(workspace_bp)
    app.register_blueprint(pdf_workflow_bp)
    app.register_blueprint(aichat_bp)
    app.register_blueprint(studio_bp)
    # Task files and update hints belong to File Service. The old URL remains
    # a compatibility alias; both mounts use the same handlers and state.
    app.register_blueprint(task_bundle_bp, url_prefix="/api/files/tasks", name="file_tasks")
    app.register_blueprint(task_bundle_bp)
    app.register_blueprint(project_chat_files_bp)
    from backend.services.files.task_summary_language_service import install_task_summary_display
    install_task_summary_display(app)
    from backend.routes.mapcore_live_adapter import install as install_mapcore
    install_mapcore(app)
