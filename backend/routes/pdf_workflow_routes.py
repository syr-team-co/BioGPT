from __future__ import annotations

import json

from flask import Blueprint, Response, jsonify, request, send_from_directory, stream_with_context

from app_config import CONFIG
from backend.services.shared.openai_client_service import resolve_openai_route
from backend.services.workflow.pdf_stream_orchestrator_service import stream_pdf_analysis_events

pdf_workflow_bp = Blueprint("pdf_workflow", __name__, url_prefix="/api/workflow")


@pdf_workflow_bp.route("/marker_images/<path:subpath>")
def serve_marker_image(subpath):
    return send_from_directory(CONFIG.marker_output_base_wsl, subpath)


@pdf_workflow_bp.route("/pdf_analysis_stream", methods=["GET"])
def stream_pdf_analysis():
    pdf_path_win = request.args.get("filePath")
    if not pdf_path_win:
        return jsonify({"error": "Missing filePath"}), 400

    def generate():
        try:
            workflow_route = resolve_openai_route("worker", fallback_model=CONFIG.openai_model_worker)
        except Exception as e:
            yield f"data: {json.dumps({'type': 'error', 'data': f'AI route unavailable for worker: {e}'})}\n\n"
            return
        for obj in stream_pdf_analysis_events(
            pdf_path_win,
            marker_cmd=CONFIG.marker_cmd,
            marker_output_base_wsl=CONFIG.marker_output_base_wsl,
            backend_base_url=CONFIG.backend_base_url,
            llm_client=workflow_route["client"],
            llm_model=str(workflow_route.get("model") or CONFIG.openai_model_worker or "gpt-5-mini"),
        ):
            yield f"data: {json.dumps(obj)}\n\n"

    return Response(stream_with_context(generate()), mimetype="text/event-stream")
