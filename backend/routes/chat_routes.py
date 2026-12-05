from __future__ import annotations

from flask import Blueprint, jsonify, request

chat_bp = Blueprint("chat", __name__)


@chat_bp.route("/api/chat/generate_response", methods=["GET"])
def get_response_from_gpt():
    message = request.args.get("message")
    response = "response from gpt:" + str(message)
    return jsonify({"response": response}), 200
