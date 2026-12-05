"""Completion acceptance gate for execution actions.

Before an action that carries a verbatim ``source_request`` is marked
completed, one extra model turn verifies the deliverables against that
original request (files exist, answer format matches any stated contract,
required fields present). A fixable violation gets exactly one repair
iteration, then one re-check. The caller controls publication: a new frozen
contract with original wording requires passed/repaired. Historical contracts
without that requirement retain their existing completion behavior.
"""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

ACCEPTANCE_GATE_ENV = "SYRBIO_ACCEPTANCE_GATE"
ACCEPTANCE_GATE_STRICT_ENV = "SYRBIO_ACCEPTANCE_GATE_STRICT"
_MAX_PREVIEW_FILES = 6
_MAX_PREVIEW_CHARS = 4_000
_MAX_SNAPSHOT_CHARS = 20_000
_MAX_REPAIR_FILES = 5
_MAX_REPAIR_CHARS = 200_000
_TEXT_PREVIEW_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".json", ".yaml", ".yml"}


def acceptance_gate_enabled() -> bool:
    raw = str(os.environ.get(ACCEPTANCE_GATE_ENV, "1")).strip().lower()
    return raw not in {"0", "false", "off", "no"}


def acceptance_gate_strict_enabled() -> bool:
    raw = str(os.environ.get(ACCEPTANCE_GATE_STRICT_ENV, "0")).strip().lower()
    return raw in {"1", "true", "on", "yes"}


def acceptance_gate_blocks_completion(acceptance_check: Any) -> bool:
    """Strict mode only: a definitive ``failed`` verdict blocks completion.

    ``error`` and ``skipped`` (and ``passed``/``repaired``) never block, so the
    gate stays fail-open for infrastructure problems even in strict mode.
    """
    if not isinstance(acceptance_check, dict):
        return False
    if str(acceptance_check.get("status") or "").strip().lower() != "failed":
        return False
    return acceptance_gate_strict_enabled()


def required_acceptance_blocked(source_request: str, acceptance_check: Any) -> bool:
    """New source-bearing tasks require an actual pass before any publication."""
    return bool(str(source_request or "").strip()) and (
        not isinstance(acceptance_check, dict) or acceptance_check.get("status") not in {"passed", "repaired"})


def _short(detail: Any, limit: int = 300) -> str:
    return str(detail or "").strip()[:limit]


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.DOTALL)
    if fence:
        text = fence.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            text = text[start : end + 1]
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("Acceptance reply is not a JSON object")
    return parsed


def _deliverable_snapshot(project_path: str, output_files: list[str]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    previews = 0
    paths = dict.fromkeys(str(item or "").strip().replace("\\", "/") for item in output_files if str(item or "").strip())
    for rel_path in list(paths)[:50]:
        host_path = os.path.join(project_path, *rel_path.split("/"))
        row: dict[str, Any] = {"path": rel_path, "exists": os.path.isfile(host_path)}
        if (
            row["exists"]
            and previews < _MAX_PREVIEW_FILES
            and Path(rel_path).suffix.lower() in _TEXT_PREVIEW_SUFFIXES
        ):
            try:
                with open(host_path, "r", encoding="utf-8", errors="replace") as handle:
                    preview = handle.read(_MAX_PREVIEW_CHARS + 1)
                    row["preview"] = preview[:_MAX_PREVIEW_CHARS]
                    row["preview_truncated"] = len(preview) > _MAX_PREVIEW_CHARS
                previews += 1
            except OSError:
                pass
        rows.append(row)
    return rows


def _snapshot_json(deliverables: list[dict[str, Any]]) -> str:
    """Budget complete JSON records, never slice serialized evidence mid-file."""
    rows = []
    for item in deliverables:
        row = dict(item)
        candidate = json.dumps({"files": rows + [row], "omitted_files": len(deliverables) - len(rows) - 1}, ensure_ascii=False)
        if len(candidate) > _MAX_SNAPSHOT_CHARS and "preview" in row:
            # JSON escaping may cost more than one byte per source character.
            # Halving is bounded, preserves valid JSON and marks lost coverage.
            row["preview_truncated"] = True
            while row["preview"] and len(candidate) > _MAX_SNAPSHOT_CHARS:
                row["preview"] = row["preview"][:len(row["preview"]) // 2]
                candidate = json.dumps({"files": rows + [row], "omitted_files": len(deliverables) - len(rows) - 1}, ensure_ascii=False)
        if len(candidate) > _MAX_SNAPSHOT_CHARS:
            break
        rows.append(row)
    return json.dumps({"files": rows, "omitted_files": len(deliverables) - len(rows)}, ensure_ascii=False)


def _repair_files(reply: dict[str, Any]) -> list[dict[str, str]]:
    """Validate the entire proposal before a file writer sees any of it."""
    files = reply.get("files")
    if not isinstance(files, list) or not 1 <= len(files) <= _MAX_REPAIR_FILES:
        actual = f"{len(files)} items" if isinstance(files, list) else type(files).__name__
        raise ValueError(f"acceptance_repair_invalid_files: expected 1-5 file objects; received {actual}")
    paths = set()
    for item in files:
        if (not isinstance(item, dict) or not isinstance(item.get("path"), str)
                or not item["path"].strip() or not isinstance(item.get("content"), str)
                or len(item["content"]) > _MAX_REPAIR_CHARS):
            raise ValueError("acceptance_repair_invalid_file: each repair requires a path and bounded complete text")
        path = item["path"].strip().replace("\\", "/")
        if path in paths:
            raise ValueError("acceptance_repair_duplicate_path: each target may occur only once")
        paths.add(path)
    return files


def _check_prompt(
    *,
    source_request: str,
    instruction: str,
    final_answer: str,
    deliverables: list[dict[str, Any]],
    after_repair: bool,
    contract_context: str = "",
) -> str:
    repair_note = (
        "A repair was just applied. Re-verify once against the ORIGINAL REQUEST; "
        "this is the final check. The refreshed file previews below are the current "
        "evidence for repaired files; the completion summary predates the repair.\n\n"
        if after_repair
        else ""
    )
    layers = f"Frozen contract layers (not a new permission grant):\n{contract_context}\n\n" if contract_context else ""
    return (
        "[Acceptance Check]\n"
        "You are the same Specialist who just executed this action. Verify the actual "
        "deliverables against the ORIGINAL REQUEST below. The original request is "
        "authoritative for constraints, answer options, and output format; the planner "
        "instruction is secondary context.\n\n"
        f"{repair_note}"
        "=== ORIGINAL REQUEST (verbatim; authoritative for constraints, answer options, and output format) ===\n"
        f"{source_request}\n"
        "=== END ORIGINAL REQUEST ===\n\n"
        f"Planner instruction:\n{instruction[:4_000]}\n\n"
        f"{layers}"
        f"Unwrapped completion summary (separate from deliverable file contents):\n{final_answer[:4_000]}\n\n"
        "Deliverables (existence flags and text previews):\n"
        f"{_snapshot_json(deliverables)}\n\n"
        "Check: required output files exist; the answer format matches any stated "
        "contract (e.g. 'answer must be one of the listed options'); required fields "
        "are present. Apply a file/field-specific format requirement to that file/field, "
        "not to the execution summary, report prose or platform-appended limitations. "
        "If the request separately constrains the direct textual answer, check the "
        "unwrapped summary, not UI formatting. A truncated preview is not evidence that "
        "the file lacks the omitted content. Use fixable only for a concrete bounded "
        "file-format repair: never change an analysis value or conclusion, and do not "
        "create a new answer file to repair platform display text. Reply with ONLY a JSON object:\n"
        '{"verdict": "pass" | "fixable" | "fail", "detail": "<short reason>", '
        '"repair_instruction": "<only when verdict is fixable: a concrete, small fix '
        'such as rewriting one answer/report file to match the required format>"}'
    )


def _repair_prompt(*, repair_instruction: str, output_dir: str, source_request: str = "", deliverables=None,
                   contract_context: str = "") -> str:
    layers = f"Frozen contract layers (unchanged):\n{contract_context}\n" if contract_context else ""
    return (
        "[Acceptance Repair]\n"
        "Apply exactly this file-format fix to your deliverables, without recomputing "
        "the analysis or changing numerical results or scientific conclusions:\n"
        f"{repair_instruction[:2_000]}\n\n"
        f"Original request: {source_request}\n"
        f"{layers}"
        f"Inspected files: {_snapshot_json(deliverables or [])}\n"
        f"You may only rewrite files under '{output_dir}'. Provide 1-5 small complete "
        "text files, at most 200000 characters each. File edits do not update the "
        "execution summary or UI display. Reply with ONLY a JSON object:\n"
        '{"files": [{"path": "<project-relative path under the output dir>", '
        '"content": "<full corrected file content>"}]}'
    )


def _apply_repair_files(
    *,
    project_path: str,
    output_dir: str,
    files: Any,
) -> list[str]:
    """Write model-proposed corrected files, restricted to the run's output dir."""
    written: list[str] = []
    clean_output_dir = str(output_dir or "").strip().replace("\\", "/").strip("/")
    if not clean_output_dir:
        return written
    root = os.path.realpath(os.path.join(project_path, *clean_output_dir.split("/")))
    project_root = os.path.realpath(project_path)
    if not root.startswith(project_root + os.sep):
        raise ValueError("Repairs must stay inside the project's private output directory")
    for item in list(files or [])[:_MAX_REPAIR_FILES]:
        if not isinstance(item, dict):
            continue
        rel_path = str(item.get("path") or "").strip().replace("\\", "/").strip("/")
        content = item.get("content")
        if not rel_path or not isinstance(content, str) or len(content) > _MAX_REPAIR_CHARS:
            continue
        if not (rel_path == clean_output_dir or rel_path.startswith(clean_output_dir + "/")):
            continue
        host_path = os.path.realpath(os.path.join(project_path, *rel_path.split("/")))
        if host_path != root and not host_path.startswith(root + os.sep):
            continue
        if os.path.exists(host_path) and os.stat(host_path).st_nlink != 1:
            raise ValueError("Hard-linked deliverables cannot be repaired")
        os.makedirs(os.path.dirname(host_path), exist_ok=True)
        with open(host_path, "w", encoding="utf-8") as handle:
            handle.write(content)
        written.append(rel_path)
    return written


def run_acceptance_gate(
    *,
    source_request: str,
    instruction: str,
    project_path: str,
    output_dir: str,
    output_files: list[str],
    final_answer: str,
    request_agent_turn: Callable[[str], str],
    apply_repair_files: Callable[[Any], list[str]] | None = None,
    contract_schema_version: int | None = None,
    contract_context: str = "",
    resolution_review_required: bool = False,
) -> dict[str, Any]:
    """Return ``{"status": passed|repaired|failed|skipped|error, "detail": str}``.

    ``request_agent_turn`` performs one model turn in the executor's existing
    model transport and returns reply text. Infrastructure errors are returned
    as ``status: error``; they do not authorize a required publication.
    """
    from backend.services.mapcore.execution_semantics import source_request as bound_request
    clean_source_request = bound_request(source_request, v2=contract_schema_version == 2)
    # New policy is separate from the legacy 4k advisory instruction preview.
    # It reaches check, repair AND recheck intact; no model may rewrite it.
    if contract_schema_version != 2:
        contract_context = ""
    if not isinstance(contract_context, str) or len(contract_context) > (64000 if resolution_review_required else 40000):
        return {"status": "error", "detail": "Invalid frozen contract context budget"}
    if not clean_source_request:
        return {"status": "skipped", "detail": "No source_request on this action."}
    if not acceptance_gate_enabled():
        return {"status": "skipped", "detail": f"Disabled via {ACCEPTANCE_GATE_ENV}=0."}
    try:
        verdict = _extract_json_object(
            request_agent_turn(
                _check_prompt(
                    source_request=clean_source_request,
                    instruction=str(instruction or ""),
                    final_answer=str(final_answer or ""),
                    deliverables=_deliverable_snapshot(project_path, list(output_files or [])),
                    after_repair=False,
                    contract_context=contract_context,
                )
            )
        )
        status = str(verdict.get("verdict") or "").strip().lower()
        detail = _short(verdict.get("detail"))
        if status not in {"pass", "fixable", "fail"}:
            raise ValueError("acceptance_invalid_verdict: expected pass, fixable or fail")
        if resolution_review_required and verdict.get("assumption_resolutions_verified") is not True:
            return {"status": "failed", "detail": detail or "Evidence-backed interpretations were not verified; clarification is required."}
        if status == "pass":
            return {"status": "passed", "detail": detail or "Deliverables match the original request.",
                    **({"assumption_resolutions_verified": True} if resolution_review_required else {})}
        if status != "fixable":
            return {"status": "failed", "detail": detail or "Deliverables do not satisfy the original request."}
        repair_instruction = _short(verdict.get("repair_instruction"), 2_000)
        if not repair_instruction:
            return {"status": "failed", "detail": detail or "Fixable violation reported without a repair instruction."}
        repair_reply = _extract_json_object(
            request_agent_turn(
                _repair_prompt(repair_instruction=repair_instruction, output_dir=output_dir,
                    source_request=clean_source_request,
                    contract_context=contract_context,
                    deliverables=_deliverable_snapshot(project_path, list(output_files or [])))
            )
        )
        proposals = _repair_files(repair_reply)
        written = apply_repair_files(proposals) if apply_repair_files else _apply_repair_files(
            project_path=project_path,
            output_dir=output_dir,
            files=proposals,
        )
        if not written:
            return {"status": "failed", "detail": _short(f"Repair produced no applicable file: {detail}")}
        recheck = _extract_json_object(
            request_agent_turn(
                _check_prompt(
                    source_request=clean_source_request,
                    instruction=str(instruction or ""),
                    final_answer=str(final_answer or ""),
                    # Newly created/repaired targets must not be hidden behind
                    # six old previews, nor represented twice with stale text.
                    deliverables=_deliverable_snapshot(project_path, written + list(output_files or [])),
                    after_repair=True,
                    contract_context=contract_context,
                )
            )
        )
        recheck_detail = _short(recheck.get("detail"))
        recheck_status = str(recheck.get("verdict") or "").strip().lower()
        if recheck_status not in {"pass", "fixable", "fail"}:
            raise ValueError("acceptance_invalid_recheck: expected pass, fixable or fail")
        if resolution_review_required and recheck.get("assumption_resolutions_verified") is not True:
            return {"status": "failed", "detail": recheck_detail or "Interpretation verification was not preserved after format repair."}
        if recheck_status == "pass":
            return {"status": "repaired", "detail": recheck_detail or f"Repaired: {detail}",
                    "repaired_paths": written,
                    **({"assumption_resolutions_verified": True} if resolution_review_required else {})}
        return {"status": "failed", "detail": recheck_detail or detail or "Re-check after repair still reports a violation."}
    except Exception as exc:
        log.warning("[AcceptanceGate] Gate unavailable; caller must enforce publication policy: %s", exc)
        return {"status": "error", "detail": _short(exc)}
