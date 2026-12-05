from __future__ import annotations

import json
import re
from typing import Any

from flask import Blueprint, jsonify, request

from app_config import CONFIG
from backend.services.biolab.project_flow_service import publish_plan_update
from backend.services.shared.openai_client_service import resolve_openai_route
from backend.services.workflow.workflow_reference_service import (
    import_workflow_reference,
    list_project_workflow_references,
    list_workflow_references,
    save_workflow_reference,
)
from util import final_data

workflow_bp = Blueprint("workflow_planner", __name__, url_prefix="/api/workflow")

PLANNER_PROMPT = """
You are a bioinformatics workflow architect.
Turn the user's request into a compact, editable workflow draft.

Return pure JSON with this shape:
{
  "plan_name": "short name",
  "goal": "one-sentence goal",
  "steps": [
    {
      "id": "stable_snake_case_id",
      "title": "short step title",
      "description": "one concise sentence",
      "scientific_purpose": "why this step matters",
      "depends_on": ["upstream_step_id"],
      "required_inputs": ["human-readable data object"],
      "expected_outputs": ["human-readable output object"],
      "method": "recommended analysis method",
      "completion_criteria": ["observable done condition"],
      "applicability_conditions": ["when this step is appropriate"],
      "limitations": ["important caveat"]
    }
  ]
}

Requirements:
- Include 3-20 concrete scientific or analytical steps.
- Use depends_on to represent branching and merging; do not force a linear chain.
- Describe data objects, methods, completion criteria, applicability, and limitations without inventing file paths.
- Keep ids unique and only use letters, numbers, underscores, dots, colons, or hyphens.
- Do not include markdown fences or commentary outside the JSON.
""".strip()


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        text = fenced.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("Planner response must be a JSON object")
    return payload


def _normalize_plan(payload: dict[str, Any], user_input: str) -> dict[str, Any]:
    raw_steps = payload.get("steps")
    if not isinstance(raw_steps, list):
        raise ValueError("Planner response does not contain a steps array")

    steps: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for index, raw_step in enumerate(raw_steps[:20]):
        if not isinstance(raw_step, dict):
            continue
        raw_id = str(raw_step.get("id") or f"step_{index + 1}").strip()
        step_id = re.sub(r"[^a-zA-Z0-9_.:-]+", "_", raw_id).strip("_") or f"step_{index + 1}"
        if step_id in seen_ids:
            step_id = f"{step_id}_{index + 1}"
        seen_ids.add(step_id)
        depends_on = raw_step.get("depends_on")
        if not isinstance(depends_on, list):
            depends_on = [] if index == 0 else [steps[-1]["id"]] if steps else []
        def text_list(key: str, *, limit: int = 20) -> list[str]:
            value = raw_step.get(key)
            return [str(item).strip()[:400] for item in value[:limit] if str(item).strip()] if isinstance(value, list) else []

        steps.append(
            {
                "id": step_id,
                "title": str(raw_step.get("title") or step_id).strip()[:160] or step_id,
                "description": str(raw_step.get("description") or "").strip()[:500],
                "scientific_purpose": str(raw_step.get("scientific_purpose") or "").strip()[:500],
                "depends_on": [str(item).strip() for item in depends_on if str(item).strip()],
                "required_inputs": text_list("required_inputs"),
                "expected_outputs": text_list("expected_outputs"),
                "method": str(raw_step.get("method") or "").strip()[:800],
                "completion_criteria": text_list("completion_criteria"),
                "applicability_conditions": text_list("applicability_conditions"),
                "limitations": text_list("limitations"),
            }
        )

    if not steps:
        raise ValueError("Planner returned no usable steps")

    valid_ids = {step["id"] for step in steps}
    for step in steps:
        step["depends_on"] = [item for item in step["depends_on"] if item in valid_ids and item != step["id"]]

    return {
        "plan_name": str(payload.get("plan_name") or "Workflow draft").strip()[:180] or "Workflow draft",
        "goal": str(payload.get("goal") or user_input).strip()[:600],
        "steps": steps,
    }


@workflow_bp.route("/plan", methods=["POST"])
def generate_workflow_plan():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(final_data(400, "Invalid JSON body", None)), 400

    user_input = str(data.get("userInput") or "").strip()
    if not user_input:
        return jsonify(final_data(400, "userInput is required", None)), 400
    if len(user_input) > 12000:
        return jsonify(final_data(400, "userInput is too long", None)), 400

    try:
        # Workflow planning deliberately shares the one user-facing Worker route.
        # Changing the Worker provider/model in Settings therefore changes both.
        llm_route = resolve_openai_route("worker", fallback_model=(CONFIG.openai_model_worker or "gpt-5-mini"))
        client = llm_route["client"]
        model = str(llm_route.get("model") or CONFIG.openai_model_worker or "gpt-5-mini").strip()
        response = client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": PLANNER_PROMPT},
                {"role": "user", "content": user_input},
            ],
            temperature=0.3,
        )
        raw_content = response.choices[0].message.content or "{}"
        plan = _normalize_plan(_extract_json_object(raw_content), user_input)
        plan["model_route"] = "worker"
        plan["model"] = model
        return jsonify(final_data(200, "ok", plan)), 200
    except Exception as exc:
        return jsonify(final_data(500, f"Planning failed: {exc}", None)), 500


@workflow_bp.route("/references", methods=["GET", "POST"])
def workflow_references_endpoint():
    if request.method == "GET":
        include_history = str(request.args.get("include_history") or "").strip().lower() in {"1", "true", "yes"}
        return jsonify(final_data(200, "ok", {"references": list_workflow_references(include_history=include_history)})), 200
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(final_data(400, "Invalid JSON body", None)), 400
    try:
        reference = save_workflow_reference(data)
    except ValueError as exc:
        return jsonify(final_data(400, str(exc), None)), 400
    return jsonify(final_data(200, "Workflow reference saved", reference)), 200


@workflow_bp.route("/references/project", methods=["GET"])
def project_workflow_references_endpoint():
    folder = str(request.args.get("folder") or request.args.get("project_path") or "").strip()
    if not folder:
        return jsonify(final_data(400, "Folder required", None)), 400
    return jsonify(final_data(200, "ok", {"references": list_project_workflow_references(folder)})), 200


@workflow_bp.route("/references/import", methods=["POST"])
def import_workflow_reference_endpoint():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(final_data(400, "Invalid JSON body", None)), 400
    folder = str(data.get("folder") or data.get("project_path") or "").strip()
    workflow_id = str(data.get("workflow_id") or "").strip()
    if not folder:
        return jsonify(final_data(400, "Folder required", None)), 400
    if not workflow_id:
        return jsonify(final_data(400, "workflow_id required", None)), 400
    try:
        raw_version = data.get("version")
        version = int(raw_version) if raw_version not in (None, "") else None
        reference, plan = import_workflow_reference(
            folder,
            workflow_id=workflow_id,
            version=version,
            selected_step_ids=data.get("selected_step_ids") if isinstance(data.get("selected_step_ids"), list) else None,
            import_mode=str(data.get("import_mode") or "method_reference").strip(),
        )
    except (TypeError, ValueError) as exc:
        return jsonify(final_data(400, str(exc), None)), 400
    publish_plan_update(folder, plan)
    return jsonify(
        final_data(
            200,
            "Workflow reference imported",
            {"reference": reference, "plan": plan},
        )
    ), 200
