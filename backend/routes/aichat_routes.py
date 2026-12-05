from __future__ import annotations

import os
from pathlib import Path

from flask import (
    Blueprint,
    Response,
    jsonify,
    request,
    send_file,
    stream_with_context,
)

from backend.services.aichat.aichat_intent_service import (
    FILES_ROOT,
    resolve_default_file_context,
)
from backend.services.aichat.aichat_runtime_service import stop_session_runtime
from backend.services.aichat.aichat_stream_service import process_request_generator
from backend.services.aichat.aichat_worker_service import (
    AI_CHAT_DEFAULT_WORKER_NAME,
    ensure_default_ai_chat_worker,
)
from backend.services.aichat.image_artifact_service import (
    append_artifact_annotation,
    create_image_edit_version,
    get_artifact_by_id,
    infer_fig_notes_for_artifact,
    list_artifacts_for_chat,
    public_artifact_payload,
)
from backend.services.gateway.binding_engine import BindingResolutionError
from backend.services.gateway.gateway_engine import worker_gateway
from backend.services.specialist.specialist_system_service import specialist_system
from util import final_data, generate_conversation_name

aichat_bp = Blueprint("aichat", __name__)


def _get_chat_repository():
    from backend.repositories.chat_repository import chat_repository

    return chat_repository


def _get_user_path_repository():
    from backend.repositories.user_path_repository import user_path_repository

    return user_path_repository


def _resolve_aichat_project_path(
    *,
    chat_id,
    requested_working_dir: str,
    chat_repository,
    user_path_repository,
) -> str:
    configured_path = (
        str(requested_working_dir or "").strip()
        or str(chat_repository.get_conversation_working_dir(chat_id) or "").strip()
        or str(user_path_repository.get_default_file_path("user1") or "").strip()
        or FILES_ROOT
    )
    resolved_path, _available_files, _files_context = resolve_default_file_context(
        lambda _username: configured_path
    )
    if resolved_path and os.path.isdir(resolved_path):
        return str(resolved_path)
    os.makedirs(FILES_ROOT, exist_ok=True)
    return FILES_ROOT


def _prepare_aichat_gateway_command(
    *,
    data: dict,
    chat_id,
    project_path: str,
    worker_context: dict,
    action: str,
):
    command = {
        **dict(data or {}),
        "chat_id": chat_id,
        "current_folder": project_path,
        "worker_id": worker_context.get("worker_id"),
        "worker_name": worker_context.get("worker_name"),
        "worker_type": worker_context.get("worker_type"),
    }
    return worker_gateway.prepare_aichat_command(
        command,
        action=action,
        actor_id=str(data.get("actor_id") or "user"),
    )


def _aichat_gateway_metadata(prepared) -> dict:
    return {
        "project_id": prepared.envelope.project_id,
        "message_id": prepared.envelope.message_id,
        "session_id": prepared.binding.session_id,
        "decision_id": prepared.binding.decision_id,
        "binding_source": prepared.binding.binding_source,
        "specialist_profile_id": prepared.binding.specialist_profile_id,
        "specialist_instance_id": prepared.binding.specialist_instance_id,
    }


def _bound_aichat_worker_context(
    worker_context: dict,
    *,
    project_path: str,
    prepared,
) -> dict:
    context = dict(worker_context or {})
    binding = prepared.binding
    if binding.worker_id:
        context["worker_id"] = binding.worker_id
    if binding.worker_name:
        context["worker_name"] = binding.worker_name
    if binding.worker_type:
        context["worker_type"] = binding.worker_type
    context.update(
        {
            "project_path": project_path,
            "gateway_project_id": prepared.envelope.project_id,
            "gateway_message_id": prepared.envelope.message_id,
            "gateway_session_id": binding.session_id,
            "binding_decision_id": binding.decision_id,
            "binding_source": binding.binding_source,
            "specialist_profile_id": binding.specialist_profile_id,
            "specialist_instance_id": binding.specialist_instance_id,
        }
    )
    if binding.specialist_instance_id:
        try:
            instance = specialist_system.get_instance(
                project_path=project_path,
                instance_id=binding.specialist_instance_id,
            )
            environment_version_id = str(
                getattr(instance, "environment_version_id", "") or ""
            ).strip()
            if environment_version_id:
                context["docker_image_id"] = environment_version_id
            context["environment_version_id"] = environment_version_id or None
        except Exception:
            pass
    return context


def _aichat_gateway_error(exc: Exception):
    status = 409 if isinstance(exc, BindingResolutionError) else 503
    message = (
        "AIChat Specialist binding could not be resolved."
        if status == 409
        else "Gateway could not prepare the AIChat command."
    )
    return jsonify(final_data(status, message, {"reason": str(exc)})), status


@aichat_bp.route("/api/chat/model", methods=["POST"])
@aichat_bp.route("/chat/model", methods=["POST"])
def simulate_response():
    data = request.get_json() or {}
    user_input = data.get("userInput")
    chat_id = data.get("chatId")
    request_working_dir = str(data.get("workingDir") or "").strip()

    if not user_input or not chat_id:
        return jsonify({"error": "userInput and chatId are required"}), 400

    chat_repository = _get_chat_repository()
    user_path_repository = _get_user_path_repository()
    if request_working_dir:
        chat_repository.update_conversation_working_dir(chat_id, request_working_dir)
    project_path = _resolve_aichat_project_path(
        chat_id=chat_id,
        requested_working_dir=request_working_dir,
        chat_repository=chat_repository,
        user_path_repository=user_path_repository,
    )
    worker_context = ensure_default_ai_chat_worker()
    try:
        gateway_command = _prepare_aichat_gateway_command(
            data=data,
            chat_id=chat_id,
            project_path=project_path,
            worker_context=worker_context,
            action="send",
        )
    except Exception as gateway_err:
        return _aichat_gateway_error(gateway_err)
    worker_context = _bound_aichat_worker_context(
        worker_context,
        project_path=project_path,
        prepared=gateway_command,
    )

    user_message_id = chat_repository.store_message(
        chat_id=chat_id,
        message_text=user_input,
        sender_type="user",
    )

    stream = process_request_generator(
        chat_id,
        user_input,
        user_message_id,
        get_recent_messages_fn=chat_repository.get_recent_messages,
        store_message_fn=chat_repository.store_message,
        get_default_file_path_fn=lambda _username: project_path,
        worker_context=worker_context,
    )
    response = Response(stream_with_context(stream), mimetype="application/x-ndjson")
    response.headers["X-Gateway-Project-Id"] = gateway_command.envelope.project_id
    response.headers["X-Gateway-Message-Id"] = gateway_command.envelope.message_id
    response.headers["X-Gateway-Session-Id"] = gateway_command.binding.session_id
    response.headers["X-Binding-Decision-Id"] = gateway_command.binding.decision_id
    if gateway_command.binding.specialist_instance_id:
        response.headers["X-Specialist-Instance-Id"] = (
            gateway_command.binding.specialist_instance_id
        )
    return response


@aichat_bp.route("/api/chat/list", methods=["GET"])
def get_conversations():
    chat_repository = _get_chat_repository()
    username = request.args.get("username")
    if not username:
        conversations = chat_repository.get_all_conversations()
        if conversations:
            return jsonify(final_data(200, "ok", conversations)), 200
        return jsonify(final_data(404, "No conversations found for this user", None)), 404

    conversations = chat_repository.get_conversations_by_username(username)
    if conversations:
        return jsonify(final_data(200, "ok", conversations)), 200
    return jsonify(final_data(404, "No conversations found for this user", None)), 404


@aichat_bp.route("/api/chat/<chat_id>/image-artifacts", methods=["GET"])
def list_chat_image_artifacts_route(chat_id):
    artifacts = [
        artifact
        for artifact in (public_artifact_payload(row) for row in list_artifacts_for_chat(chat_id))
        if artifact
    ]
    picture_list = [
        {
            "id": idx,
            "path": artifact.get("publicUrl") or artifact.get("filePath") or "",
            "name": Path(str(artifact.get("filePath") or artifact.get("publicUrl") or "")).name or "Generated Result",
            "imageId": artifact.get("imageId"),
            "artifact": artifact,
        }
        for idx, artifact in enumerate(artifacts)
    ]
    return jsonify(final_data(200, "ok", {"pictureList": picture_list, "artifacts": artifacts})), 200


@aichat_bp.route("/api/chat/image-artifact/<image_id>", methods=["GET"])
def get_image_artifact_route(image_id):
    artifact = public_artifact_payload(get_artifact_by_id(image_id))
    if artifact:
        return jsonify(final_data(200, "ok", {"artifact": artifact})), 200
    return jsonify(final_data(404, "Image artifact not found", None)), 404


@aichat_bp.route("/api/chat/image-artifact/<image_id>/edit", methods=["POST"])
def create_image_artifact_edit_route(image_id):
    data = request.get_json() or {}
    prompt = str(data.get("prompt") or "").strip()
    annotation = data.get("annotation") if isinstance(data.get("annotation"), dict) else None
    overwrite = bool(data.get("overwrite") or data.get("mode") == "overwrite")
    try:
        artifact_row = create_image_edit_version(image_id, prompt=prompt, annotation=annotation, overwrite=overwrite)
    except FileNotFoundError as exc:
        return jsonify(final_data(404, str(exc), None)), 404
    except ValueError as exc:
        return jsonify(final_data(400, str(exc), None)), 400
    if artifact_row:
        artifact = public_artifact_payload(artifact_row)
        return jsonify(final_data(200, "ok", {"artifact": artifact, "path": artifact.get("publicUrl") if artifact else None})), 200
    return jsonify(final_data(404, "Image artifact not found", None)), 404


@aichat_bp.route("/api/chat/image-artifact/<image_id>/annotations", methods=["POST"])
def add_image_artifact_annotation_route(image_id):
    data = request.get_json() or {}
    annotation = data.get("annotation") if isinstance(data.get("annotation"), dict) else data
    artifact = public_artifact_payload(append_artifact_annotation(image_id, annotation))
    if artifact:
        return jsonify(final_data(200, "ok", {"artifact": artifact})), 200
    return jsonify(final_data(404, "Image artifact not found", None)), 404


@aichat_bp.route("/api/chat/image-artifact/<image_id>/infer-fig-notes", methods=["POST"])
def infer_image_artifact_fig_notes_route(image_id):
    data = request.get_json() or {}
    hint = str(data.get("hint") or data.get("prompt") or "").strip()
    force = bool(data.get("force"))
    artifact = public_artifact_payload(infer_fig_notes_for_artifact(image_id, user_hint=hint, force=force))
    if artifact:
        return jsonify(final_data(200, "ok", {"artifact": artifact})), 200
    return jsonify(final_data(404, "Image artifact not found", None)), 404


@aichat_bp.route("/api/chat/workDir", methods=["GET"])
def get_conversation_working_dir_route():
    chat_repository = _get_chat_repository()
    chat_id = request.args.get("chatId")
    if not chat_id:
        return jsonify(final_data(400, "Chat ID is required", None)), 400
    return jsonify(final_data(200, "ok", {"workDir": chat_repository.get_conversation_working_dir(chat_id)})), 200


@aichat_bp.route("/api/chat/workDir", methods=["POST"])
def update_conversation_working_dir_route():
    chat_repository = _get_chat_repository()
    data = request.get_json() or {}
    chat_id = data.get("chatId")
    working_dir = str(data.get("workingDir") or "").strip()
    if not chat_id:
        return jsonify(final_data(400, "Chat ID is required", None)), 400
    if working_dir and not os.path.isdir(working_dir):
        return jsonify(final_data(400, "Working directory does not exist", {"workDir": working_dir})), 400
    rows_affected = chat_repository.update_conversation_working_dir(chat_id, working_dir)
    if rows_affected > 0:
        return jsonify(final_data(200, "ok", {"workDir": working_dir})), 200
    return jsonify(final_data(404, "Conversation not found", None)), 404


@aichat_bp.route("/api/chat", methods=["GET"])
def get_messages():
    chat_repository = _get_chat_repository()
    conversation_id = request.args.get("chatId")
    if not conversation_id:
        return jsonify(final_data(400, "Conversation ID is required", None)), 400

    messages = chat_repository.get_messages_by_conversation_id(conversation_id)
    if messages:
        return jsonify(final_data(200, "ok", messages)), 200
    return jsonify(final_data(404, "No messages found for this conversation", None)), 404


@aichat_bp.route("/api/file", methods=["GET"])
def get_file():
    chat_repository = _get_chat_repository()
    message_id = request.args.get("message_id")
    if not message_id:
        return jsonify({"error": "Message ID is required"}), 400

    file_path = chat_repository.get_message_file_by_id(message_id)
    if file_path and os.path.exists(file_path):
        try:
            return send_file(file_path)
        except Exception as e:
            return jsonify({"error": "Error sending file", "details": str(e)}), 500
    return jsonify({"error": "File not found"}), 404


@aichat_bp.route("/api/chat", methods=["POST"])
def create_conversation_route():
    chat_repository = _get_chat_repository()
    data = {}
    try:
        data = request.get_json() or {}
    except Exception:
        print("No request body data")

    username = data.get("username") if data.get("username") else ""
    new_conversation_name = data.get("conversation_name") if data.get("conversation_name") else generate_conversation_name()

    new_conversation_id = chat_repository.create_new_conversation(username, new_conversation_name)
    chat_repository.store_message(
        chat_id=new_conversation_id,
        message_text=f"I am {AI_CHAT_DEFAULT_WORKER_NAME}. What can I help you analyze?",
        sender_type="model",
    )

    conversations = chat_repository.get_all_conversations()
    if conversations:
        return jsonify(final_data(200, "ok", {"id": new_conversation_id, "name": new_conversation_name})), 200
    return jsonify(final_data(404, "No conversations found for this user", None)), 404


@aichat_bp.route("/api/chat", methods=["DELETE"])
def delete_conversation_route():
    chat_repository = _get_chat_repository()
    user_path_repository = _get_user_path_repository()
    chat_id = request.args.get("chatId")
    if not chat_id:
        return jsonify(final_data(400, "Chat ID is required", None)), 400

    worker_context = ensure_default_ai_chat_worker()
    project_path = _resolve_aichat_project_path(
        chat_id=chat_id,
        requested_working_dir="",
        chat_repository=chat_repository,
        user_path_repository=user_path_repository,
    )
    try:
        gateway_command = _prepare_aichat_gateway_command(
            data=dict(request.args),
            chat_id=chat_id,
            project_path=project_path,
            worker_context=worker_context,
            action="delete",
        )
    except Exception as gateway_err:
        return _aichat_gateway_error(gateway_err)
    worker_context = _bound_aichat_worker_context(
        worker_context,
        project_path=project_path,
        prepared=gateway_command,
    )

    rows_affected = chat_repository.delete_conversation(chat_id)
    if rows_affected > 0:
        try:
            stop_session_runtime(chat_id, worker_context=worker_context)
        except Exception:
            pass
        return jsonify(
            final_data(
                200,
                "Conversation deleted successfully",
                {"gateway": _aichat_gateway_metadata(gateway_command)},
            )
        ), 200
    return jsonify(final_data(404, "Conversation not found or delete failed", None)), 404


@aichat_bp.route("/api/chat", methods=["PUT"])
def hide_messages_route():
    chat_repository = _get_chat_repository()
    user_path_repository = _get_user_path_repository()
    chat_id = request.args.get("chatId")
    if not chat_id:
        return jsonify(final_data(400, "Chat ID is required", None)), 400

    worker_context = ensure_default_ai_chat_worker()
    project_path = _resolve_aichat_project_path(
        chat_id=chat_id,
        requested_working_dir="",
        chat_repository=chat_repository,
        user_path_repository=user_path_repository,
    )
    try:
        gateway_command = _prepare_aichat_gateway_command(
            data=dict(request.args),
            chat_id=chat_id,
            project_path=project_path,
            worker_context=worker_context,
            action="clear",
        )
    except Exception as gateway_err:
        return _aichat_gateway_error(gateway_err)
    worker_context = _bound_aichat_worker_context(
        worker_context,
        project_path=project_path,
        prepared=gateway_command,
    )

    rows_affected = chat_repository.hide_messages_by_chat_id(chat_id)
    if rows_affected > 0:
        try:
            stop_session_runtime(chat_id, worker_context=worker_context)
        except Exception:
            pass
        chat_repository.store_message(
            chat_id=chat_id,
            message_text=f"I am {AI_CHAT_DEFAULT_WORKER_NAME}. What can I help you analyze?",
            sender_type="model",
        )
        return jsonify(
            final_data(200, "ok", {"gateway": _aichat_gateway_metadata(gateway_command)})
        ), 200
    return jsonify(final_data(404, "No messages found or update failed", None)), 404
