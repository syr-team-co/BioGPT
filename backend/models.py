from __future__ import annotations

from datetime import datetime

from backend.extensions import db


class FileModel(db.Model):
    """Legacy SQLAlchemy file metadata table.

    Most new file metadata flows use the JSON registry under ``instance/`` now,
    but the baseline Alembic migration still creates this table and a few tests
    exercise route compatibility against it. Keeping the model here ensures
    ``db.create_all()`` and legacy imports stay in sync with the documented
    schema.
    """

    __tablename__ = "files"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    file_name = db.Column(db.String(255), nullable=True)
    extension = db.Column(db.String(50), nullable=True)
    size_bytes = db.Column(db.BigInteger, nullable=True)
    sha256 = db.Column(db.String(128), nullable=True)
    mime_type = db.Column(db.String(255), nullable=True)
    storage_path = db.Column(db.Text, nullable=True)
    modified_time = db.Column(db.DateTime, nullable=True)


class ProjectPlanModel(db.Model):
    """Legacy persisted project plan table.

    Runtime plan state is now primarily stored in the BioLab workspace bundle,
    but worker binding code and tests still rely on this compatibility table.
    """

    __tablename__ = "project_plans"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    project_path = db.Column(db.String(512), nullable=False, unique=True)
    plan_json = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)


class SavedWorkerModel(db.Model):
    __tablename__ = "saved_workers"
    id = db.Column(db.Integer, primary_key=True)
    worker_name = db.Column(db.String(100), nullable=False)
    worker_type = db.Column(db.String(50), nullable=False)
    persona_prompt = db.Column(db.Text, nullable=False)
    is_saved = db.Column(db.Boolean, default=False)
    created_at = db.Column(db.DateTime, default=datetime.now)
    docker_image_id = db.Column(db.String(200), nullable=True)


class WorkerEnvModel(db.Model):
    __tablename__ = "worker_environments"
    id = db.Column(db.Integer, primary_key=True)
    worker_db_id = db.Column(db.Integer, db.ForeignKey("saved_workers.id"), nullable=False)

    package_name = db.Column(db.String(100), nullable=False)
    package_type = db.Column(db.String(20), nullable=False)
    version_installed = db.Column(db.String(50), nullable=True)
    install_order = db.Column(db.Integer, nullable=False)
    install_time = db.Column(db.DateTime, default=datetime.now)


class WorkerPackageProfileModel(db.Model):
    __tablename__ = "worker_package_profiles"
    __table_args__ = (
        db.UniqueConstraint("worker_db_id", "package_name", "package_type", name="uq_worker_pkg_profile"),
    )

    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    worker_db_id = db.Column(db.Integer, db.ForeignKey("saved_workers.id"), nullable=False)
    package_name = db.Column(db.String(128), nullable=False)
    package_type = db.Column(db.String(20), nullable=False, default="python")
    version_installed = db.Column(db.String(64), nullable=True)
    source = db.Column(db.String(32), nullable=False, default="install")
    install_count = db.Column(db.Integer, nullable=False, default=1)
    notes = db.Column(db.Text, nullable=True)
    first_seen_at = db.Column(db.DateTime, default=datetime.now)
    last_seen_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)



class WorkflowDefinitionModel(db.Model):
    __tablename__ = "workflow_definitions"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    definition_name = db.Column(db.String(255), nullable=False)
    definition_version = db.Column(db.String(64), nullable=False)
    project_path = db.Column(db.String(512), nullable=False)
    source_plan_json = db.Column(db.JSON, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.now)


class WorkflowNodeModel(db.Model):
    __tablename__ = "workflow_nodes"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    definition_id = db.Column(db.Integer, db.ForeignKey("workflow_definitions.id"), nullable=False)
    node_id = db.Column(db.String(128), nullable=False)
    label = db.Column(db.String(512), nullable=False)
    node_type = db.Column(db.String(64), nullable=False, default="task")
    worker_type = db.Column(db.String(128), nullable=True)
    config_json = db.Column(db.JSON, nullable=True)
    retry_policy_json = db.Column(db.JSON, nullable=True)
    timeout_seconds = db.Column(db.Integer, nullable=True)
    resources_json = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)


class WorkflowEdgeModel(db.Model):
    __tablename__ = "workflow_edges"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    definition_id = db.Column(db.Integer, db.ForeignKey("workflow_definitions.id"), nullable=False)
    from_node_id = db.Column(db.String(128), nullable=False)
    to_node_id = db.Column(db.String(128), nullable=False)
    condition_expr = db.Column(db.String(512), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)


class WorkflowRunModel(db.Model):
    __tablename__ = "workflow_runs"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    definition_id = db.Column(db.Integer, db.ForeignKey("workflow_definitions.id"), nullable=False)
    project_path = db.Column(db.String(512), nullable=False)
    state = db.Column(db.String(64), nullable=False, default="READY")
    created_at = db.Column(db.DateTime, default=datetime.now)
    started_at = db.Column(db.DateTime, nullable=True)
    finished_at = db.Column(db.DateTime, nullable=True)
    last_error = db.Column(db.Text, nullable=True)


class WorkflowNodeRunModel(db.Model):
    __tablename__ = "workflow_node_runs"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    run_id = db.Column(db.Integer, db.ForeignKey("workflow_runs.id"), nullable=False)
    node_id = db.Column(db.String(128), nullable=False)
    state = db.Column(db.String(64), nullable=False, default="PENDING")
    attempt = db.Column(db.Integer, nullable=False, default=1)
    worker_id = db.Column(db.String(128), nullable=True)
    error_message = db.Column(db.Text, nullable=True)
    inputs_json = db.Column(db.JSON, nullable=True)
    outputs_json = db.Column(db.JSON, nullable=True)
    started_at = db.Column(db.DateTime, nullable=True)
    ended_at = db.Column(db.DateTime, nullable=True)
    updated_at = db.Column(db.DateTime, default=datetime.now, onupdate=datetime.now)


class WorkflowApprovalTicketModel(db.Model):
    __tablename__ = "workflow_approval_tickets"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    run_id = db.Column(db.Integer, db.ForeignKey("workflow_runs.id"), nullable=False)
    node_id = db.Column(db.String(128), nullable=False)
    status = db.Column(db.String(32), nullable=False, default="PENDING")
    assignee = db.Column(db.String(128), nullable=True)
    decision = db.Column(db.String(32), nullable=True)
    comment = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
    decided_at = db.Column(db.DateTime, nullable=True)


class WorkflowArtifactModel(db.Model):
    __tablename__ = "workflow_artifacts"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    run_id = db.Column(db.Integer, db.ForeignKey("workflow_runs.id"), nullable=False)
    node_run_id = db.Column(db.Integer, db.ForeignKey("workflow_node_runs.id"), nullable=True)
    node_id = db.Column(db.String(128), nullable=False)
    path = db.Column(db.Text, nullable=False)
    media_type = db.Column(db.String(128), nullable=True)
    size_bytes = db.Column(db.BigInteger, nullable=True)
    checksum = db.Column(db.String(128), nullable=True)
    metadata_json = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)


class WorkflowEventModel(db.Model):
    __tablename__ = "workflow_events"
    id = db.Column(db.Integer, primary_key=True, autoincrement=True)
    run_id = db.Column(db.Integer, db.ForeignKey("workflow_runs.id"), nullable=False)
    node_id = db.Column(db.String(128), nullable=True)
    event_type = db.Column(db.String(128), nullable=False)
    payload_json = db.Column(db.JSON, nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.now)
