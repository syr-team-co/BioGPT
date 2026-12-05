from __future__ import annotations

import base64
import csv
import hashlib
import io
import json
import re
import time
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

_TEXT_SUFFIXES = {".md", ".txt", ".log", ".yaml", ".yml", ".r", ".py"}
_TABLE_SUFFIXES = {".csv", ".tsv"}
_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
_MAX_ARTIFACTS = 10
_MAX_TOTAL_PREVIEW_CHARS = 24_000
_MAX_TEXT_PREVIEW_CHARS = 4_000
_MAX_TABLE_ROWS = 12


_RESULT_REVIEW_SCHEMA = {
    "name": "worker_result_review",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "direct_answer": {"type": "string"},
            "key_observations": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 8,
            },
            "evidence": {
                "type": "array",
                "maxItems": 12,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        "claim": {"type": "string"},
                        "source": {"type": "string"},
                        "selector": {"type": "string"},
                    },
                    "required": ["claim", "source", "selector"],
                },
            },
            "limitations": {
                "type": "array",
                "items": {"type": "string"},
                "maxItems": 8,
            },
            "goal_status": {
                "type": "string",
                "enum": ["met", "partially_met", "not_met", "needs_review"],
            },
            "next_step": {"type": "string"},
        },
        "required": [
            "direct_answer",
            "key_observations",
            "evidence",
            "limitations",
            "goal_status",
            "next_step",
        ],
    },
}


def _clean_strings(value: Any, *, limit: int = 12, max_chars: int = 800) -> list[str]:
    rows = value if isinstance(value, list) else []
    out: list[str] = []
    for item in rows:
        text = str(item or "").strip()
        if not text or text in out:
            continue
        out.append(text[:max_chars])
        if len(out) >= limit:
            break
    return out


def _safe_artifact_path(project_path: str, relative_path: str) -> Path | None:
    project_root = Path(project_path).resolve()
    raw = str(relative_path or "").strip().replace("\\", "/")
    if not raw:
        return None
    candidate = Path(raw)
    if not candidate.is_absolute():
        candidate = project_root.joinpath(*[part for part in raw.split("/") if part])
    try:
        resolved = candidate.resolve()
        resolved.relative_to(project_root)
    except (OSError, ValueError):
        return None
    return resolved if resolved.is_file() else None


def _read_text_preview(path: Path, *, max_chars: int = _MAX_TEXT_PREVIEW_CHARS) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    text = text.strip()
    if len(text) > max_chars:
        return text[:max_chars].rstrip() + "\n... [truncated]"
    return text


def _table_snapshot(path: Path, suffix: str) -> dict[str, Any]:
    delimiter = "\t" if suffix == ".tsv" else ","
    rows: list[dict[str, str]] = []
    columns: list[str] = []
    row_count = 0
    try:
        with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as fh:
            reader = csv.DictReader(fh, delimiter=delimiter)
            columns = [str(item or "").strip() for item in (reader.fieldnames or [])]
            for row in reader:
                row_count += 1
                if len(rows) < _MAX_TABLE_ROWS:
                    rows.append({str(key): str(value or "")[:500] for key, value in row.items()})
    except (OSError, csv.Error):
        return {"columns": [], "row_count": 0, "preview_rows": [], "read_error": True}
    return {
        "columns": columns[:80],
        "row_count": row_count,
        "preview_rows": rows,
    }


def _json_snapshot(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8", errors="strict"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"read_error": str(exc)[:300]}
    preview = json.dumps(payload, ensure_ascii=False, indent=2)
    return {
        "json_type": type(payload).__name__,
        "preview": preview[:_MAX_TEXT_PREVIEW_CHARS],
    }


def _notebook_snapshot(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8", errors="strict"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        return {"read_error": str(exc)[:300]}
    cells = payload.get("cells") if isinstance(payload, dict) else []
    code_cells = [cell for cell in (cells or []) if isinstance(cell, dict) and cell.get("cell_type") == "code"]
    output_text: list[str] = []
    for cell in code_cells[-4:]:
        for output in cell.get("outputs") or []:
            if not isinstance(output, dict):
                continue
            value = output.get("text") or output.get("traceback") or ""
            if isinstance(value, list):
                value = "".join(str(item) for item in value)
            text = str(value or "").strip()
            if text:
                output_text.append(text[:2_000])
    return {
        "code_cell_count": len(code_cells),
        "recent_outputs": output_text[-6:],
    }


def _image_snapshot(path: Path) -> dict[str, Any]:
    try:
        from PIL import Image

        with Image.open(path) as image:
            width, height = image.size
            image_format = str(image.format or path.suffix.lstrip(".")).lower()
        return {"width": int(width), "height": int(height), "image_format": image_format}
    except Exception as exc:
        return {"read_error": str(exc)[:300]}


def _docx_snapshot(path: Path) -> dict[str, Any]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            media = [name for name in names if name.startswith("word/media/") and not name.endswith("/")]
            document_xml = archive.read("word/document.xml")
        root = ElementTree.fromstring(document_xml)
        text_nodes = [str(node.text or "") for node in root.iter() if str(node.tag).endswith("}t")]
        preview = " ".join(item.strip() for item in text_nodes if item.strip())
        return {
            "docx_readable": True,
            "embedded_images": len(media),
            "package_parts": len(names),
            "preview": preview[:_MAX_TEXT_PREVIEW_CHARS],
        }
    except Exception as exc:
        return {"docx_readable": False, "read_error": str(exc)[:300]}


def build_artifact_snapshots(project_path: str, output_files: list[str] | None) -> list[dict[str, Any]]:
    snapshots: list[dict[str, Any]] = []
    remaining_chars = _MAX_TOTAL_PREVIEW_CHARS
    seen: set[str] = set()
    for raw_path in output_files or []:
        relative_path = str(raw_path or "").strip().replace("\\", "/")
        if not relative_path or relative_path in seen:
            continue
        seen.add(relative_path)
        resolved = _safe_artifact_path(project_path, relative_path)
        if resolved is None:
            continue
        suffix = resolved.suffix.lower()
        snapshot: dict[str, Any] = {
            "path": relative_path,
            "type": suffix.lstrip(".") or "file",
            "size_bytes": int(resolved.stat().st_size),
        }
        if suffix in _TABLE_SUFFIXES:
            snapshot.update(_table_snapshot(resolved, suffix))
        elif suffix == ".json":
            snapshot.update(_json_snapshot(resolved))
        elif suffix == ".ipynb":
            snapshot.update(_notebook_snapshot(resolved))
        elif suffix == ".docx":
            snapshot.update(_docx_snapshot(resolved))
        elif suffix in _IMAGE_SUFFIXES:
            snapshot.update(_image_snapshot(resolved))
        elif suffix in _TEXT_SUFFIXES:
            snapshot["preview"] = _read_text_preview(
                resolved,
                max_chars=min(_MAX_TEXT_PREVIEW_CHARS, max(0, remaining_chars)),
            )
        serialized = json.dumps(snapshot, ensure_ascii=False)
        remaining_chars = max(0, remaining_chars - len(serialized))
        snapshots.append(snapshot)
        if len(snapshots) >= _MAX_ARTIFACTS or remaining_chars <= 0:
            break
    return snapshots


def _review_image_blocks(project_path: str, output_files: list[str]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for raw_path in output_files:
        if len(blocks) >= 4:
            break
        relative_path = str(raw_path or "").strip().replace("\\", "/")
        if Path(relative_path).suffix.lower() not in _IMAGE_SUFFIXES:
            continue
        resolved = _safe_artifact_path(project_path, relative_path)
        if resolved is None:
            continue
        try:
            from PIL import Image

            with Image.open(resolved) as image:
                converted = image.convert("RGB")
                converted.thumbnail((1800, 1800))
                buffer = io.BytesIO()
                converted.save(buffer, format="JPEG", quality=86, optimize=True)
            encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
        except Exception:
            continue
        blocks.append({"type": "text", "text": f"Rendered document/image preview: {relative_path}"})
        blocks.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:image/jpeg;base64,{encoded}", "detail": "high"},
            }
        )
    return blocks


def _normalise_evidence(
    value: Any,
    *,
    output_files: list[str],
    runtime_sources: list[str] | None = None,
) -> list[dict[str, str]]:
    allowed = {str(item or "").strip().replace("\\", "/") for item in output_files if str(item or "").strip()}
    allowed.update(str(item or "").strip() for item in (runtime_sources or []) if str(item or "").strip())
    rows = value if isinstance(value, list) else []
    out: list[dict[str, str]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        claim = str(row.get("claim") or "").strip()
        source = str(row.get("source") or "").strip().replace("\\", "/")
        selector = str(row.get("selector") or "").strip()
        if not claim or not source or source not in allowed:
            continue
        out.append({"claim": claim[:1_200], "source": source, "selector": selector[:500]})
        if len(out) >= 12:
            break
    return out


def _completion_content(completion: Any) -> Any:
    choices = list(getattr(completion, "choices", None) or [])
    if not choices:
        return ""
    return getattr(getattr(choices[0], "message", None), "content", "")


def _parse_review_response(raw_content: Any) -> dict[str, Any]:
    if isinstance(raw_content, dict):
        return raw_content
    if isinstance(raw_content, list):
        parts: list[str] = []
        for item in raw_content:
            if isinstance(item, dict):
                value = item.get("text") or item.get("value") or ""
            else:
                value = getattr(item, "text", "") or str(item or "")
            if value:
                parts.append(str(value))
        raw_content = "".join(parts)

    text = str(raw_content or "").lstrip("\ufeff").strip()
    if not text:
        raise ValueError("Result review model returned empty content")

    candidates = [text]
    candidates.extend(
        match.group(1).strip()
        for match in re.finditer(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
        if match.group(1).strip()
    )
    decoder = json.JSONDecoder()
    for candidate in candidates:
        try:
            payload = json.loads(candidate)
        except json.JSONDecodeError:
            for start in (index for index, char in enumerate(candidate) if char == "{"):
                try:
                    payload, _end = decoder.raw_decode(candidate[start:])
                except json.JSONDecodeError:
                    continue
                if isinstance(payload, dict):
                    return payload
            continue
        if isinstance(payload, dict):
            return payload
    raise ValueError("Result review model did not return a valid JSON object")


def _json_contract_instruction() -> str:
    return (
        "Return exactly one valid JSON object and nothing else. Do not use Markdown fences. "
        "Use this exact shape: "
        '{"direct_answer":"...","key_observations":["..."],'
        '"evidence":[{"claim":"...","source":"supplied path or runtime://stdout",'
        '"selector":"row, section, or line"}],"limitations":["..."],'
        '"goal_status":"met|partially_met|not_met|needs_review","next_step":"..."}.'
    )


def _request_review_completion(
    *,
    client: Any,
    model: str,
    prompt: str,
    correction: bool = False,
    image_blocks: list[dict[str, Any]] | None = None,
) -> Any:
    content: Any = (
        [{"type": "text", "text": prompt}, *(image_blocks or [])]
        if image_blocks
        else prompt
    )
    messages = [{"role": "user", "content": content}]
    if correction:
        messages.append(
            {
                "role": "user",
                "content": (
                    "Your previous response was empty or was not valid JSON. Re-read the supplied actual outputs and "
                    + _json_contract_instruction()
                ),
            }
        )
    response_format = (
        {"type": "json_object"}
        if correction
        else {"type": "json_schema", "json_schema": _RESULT_REVIEW_SCHEMA}
    )
    try:
        return client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=0,
            response_format=response_format,
        )
    except Exception:
        try:
            return client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0,
            )
        except Exception:
            if not image_blocks:
                raise
            return client.chat.completions.create(
                model=model,
                messages=[{"role": "user", "content": prompt}],
                temperature=0,
            )


def _snapshot_fallback_digest(
    base: dict[str, Any],
    *,
    artifact_snapshots: list[dict[str, Any]],
    stdout: str,
    stderr: str,
    error: Exception,
) -> dict[str, Any]:
    observations: list[str] = []
    evidence: list[dict[str, str]] = []
    for snapshot in artifact_snapshots:
        path = str(snapshot.get("path") or "").strip()
        if not path:
            continue
        claim = ""
        selector = "artifact snapshot"
        if "row_count" in snapshot:
            columns = ", ".join(str(item) for item in (snapshot.get("columns") or [])[:8])
            claim = f"{path} contains {int(snapshot.get('row_count') or 0)} data rows"
            if columns:
                claim += f" with columns: {columns}"
            selector = "table metadata and preview rows"
        elif str(snapshot.get("preview") or "").strip():
            meaningful = []
            for line in str(snapshot.get("preview") or "").splitlines():
                clean = re.sub(r"^[#>*\-\s\d.]+", "", line).strip()
                if clean and clean not in meaningful:
                    meaningful.append(clean)
                if len(meaningful) >= 2:
                    break
            if meaningful:
                claim = f"{path}: {'; '.join(meaningful)}"[:1_200]
                selector = "text preview"
        elif "code_cell_count" in snapshot:
            claim = f"{path} contains {int(snapshot.get('code_cell_count') or 0)} code cells"
            selector = "notebook metadata"
        if not claim:
            continue
        observations.append(claim)
        evidence.append({"claim": claim, "source": path, "selector": selector})
        if len(observations) >= 6:
            break

    if not observations:
        for source, raw in (("runtime://stdout", stdout), ("runtime://stderr", stderr)):
            line = next((item.strip() for item in str(raw or "").splitlines() if item.strip()), "")
            if not line:
                continue
            claim = f"{source}: {line[:1_000]}"
            observations.append(claim)
            evidence.append({"claim": claim, "source": source, "selector": "first non-empty line"})

    base.update(
        {
            "direct_answer": (
                f"Execution produced {len(artifact_snapshots)} readable artifact snapshot(s). "
                "The verified observations below were extracted directly from those outputs, but semantic completion "
                "still needs confirmation."
            ),
            "key_observations": observations,
            "evidence": evidence,
            "limitations": [
                "The automated Specialist review returned an invalid structured response; completion was not inferred."
            ],
            "next_step": "Confirm these extracted observations or retry the Specialist result review.",
            "review_error": {
                "code": "invalid_structured_response",
                "message": str(error)[:500],
            },
        }
    )
    return base


def _review_prompt(
    *,
    instruction: str,
    completion_criteria: list[str],
    stdout: str,
    stderr: str,
    proposed_summary: str,
    artifact_snapshots: list[dict[str, Any]],
) -> str:
    return (
        "[Specialist Result Review]\n"
        "You are the same Specialist who just executed this action. The execution has finished, but the task is NOT "
        "complete until you read the actual observations and decide whether they answer the action.\n\n"
        f"Task instruction:\n{instruction}\n\n"
        f"Completion criteria:\n{json.dumps(completion_criteria, ensure_ascii=False)}\n\n"
        f"Pre-execution/proposed summary (not evidence):\n{proposed_summary[:3_000]}\n\n"
        f"Actual stdout:\n{stdout[:8_000]}\n\n"
        f"Actual stderr:\n{stderr[:4_000]}\n\n"
        "Runtime evidence source names: use runtime://stdout for claims supported by stdout and runtime://stderr for claims supported by stderr.\n\n"
        "Actual artifact snapshots:\n"
        f"{json.dumps(artifact_snapshots, ensure_ascii=False, indent=2)[:30_000]}\n\n"
        "Return a task-level result only. State concrete observed facts, not what the code intended to do. Every important "
        "claim must cite one of the supplied artifact paths. Use goal_status=met only when the actual evidence satisfies all "
        "completion criteria; use partially_met when useful work exists but a requested check or answer is missing. Explicitly "
        "list missing work and limitations. Do not claim that a report was inspected unless its snapshot contains the claim.\n\n"
        "When rendered page/image previews are supplied, inspect their visible layout, cropping, captions, readability, and "
        "page flow. A DOCX deliverable is not complete merely because the package exists.\n\n"
        f"{_json_contract_instruction()}"
    )


def review_execution_result(
    *,
    client: Any,
    model: str,
    project_path: str,
    action_id: str,
    instruction: str,
    completion_criteria: list[str] | None,
    stdout: str,
    stderr: str,
    proposed_summary: str,
    output_files: list[str] | None,
) -> dict[str, Any]:
    clean_outputs = [str(item).strip().replace("\\", "/") for item in (output_files or []) if str(item).strip()]
    artifact_snapshots = build_artifact_snapshots(project_path, clean_outputs)
    image_blocks = _review_image_blocks(project_path, clean_outputs)
    reviewed_at = int(time.time() * 1000)
    result_id_seed = f"{action_id}:{reviewed_at}:{'|'.join(clean_outputs)}"
    base = {
        "schema_version": 1,
        "result_id": f"res_{hashlib.sha256(result_id_seed.encode('utf-8')).hexdigest()[:20]}",
        "action_id": str(action_id or "").strip(),
        "review_status": "needs_attention",
        "direct_answer": "",
        "key_observations": [],
        "evidence": [],
        "limitations": [],
        "goal_status": "needs_review",
        "next_step": "Review the generated artifacts and form an evidence-linked task answer.",
        "artifacts": clean_outputs,
        "artifact_snapshots": artifact_snapshots,
        "reviewed_at": reviewed_at,
    }
    if client is None:
        base["limitations"] = ["The result review model was unavailable after execution."]
        return base

    prompt = _review_prompt(
        instruction=instruction,
        completion_criteria=_clean_strings(completion_criteria, limit=30),
        stdout=str(stdout or ""),
        stderr=str(stderr or ""),
        proposed_summary=str(proposed_summary or ""),
        artifact_snapshots=artifact_snapshots,
    )
    try:
        completion = _request_review_completion(
            client=client,
            model=model,
            prompt=prompt,
            image_blocks=image_blocks,
        )
        raw = _completion_content(completion)
        try:
            reviewed = _parse_review_response(raw)
        except Exception:
            completion = _request_review_completion(
                client=client,
                model=model,
                prompt=prompt,
                correction=True,
                image_blocks=image_blocks,
            )
            reviewed = _parse_review_response(_completion_content(completion))
    except Exception as exc:
        return _snapshot_fallback_digest(
            base,
            artifact_snapshots=artifact_snapshots,
            stdout=str(stdout or ""),
            stderr=str(stderr or ""),
            error=exc,
        )

    goal_status = str(reviewed.get("goal_status") or "needs_review").strip().lower()
    if goal_status not in {"met", "partially_met", "not_met", "needs_review"}:
        goal_status = "needs_review"
    direct_answer = str(reviewed.get("direct_answer") or "").strip()[:4_000]
    runtime_sources = []
    if str(stdout or "").strip():
        runtime_sources.append("runtime://stdout")
    if str(stderr or "").strip():
        runtime_sources.append("runtime://stderr")
    evidence = _normalise_evidence(
        reviewed.get("evidence"),
        output_files=clean_outputs,
        runtime_sources=runtime_sources,
    )
    key_observations = _clean_strings(reviewed.get("key_observations"), limit=8, max_chars=1_200)
    limitations = _clean_strings(reviewed.get("limitations"), limit=8, max_chars=1_200)

    gate_reasons: list[str] = []
    if not direct_answer:
        gate_reasons.append("The Specialist did not provide a direct task answer.")
    if not evidence:
        gate_reasons.append("No evidence-linked claim was produced from the actual artifacts.")
    if goal_status == "met" and not key_observations:
        gate_reasons.append("A completed task must include at least one concrete observation.")
    docx_snapshots = [item for item in artifact_snapshots if str(item.get("type") or "") == "docx"]
    if docx_snapshots:
        if any(item.get("docx_readable") is not True for item in docx_snapshots):
            gate_reasons.append("The DOCX package could not be opened and inspected.")
        if not image_blocks:
            gate_reasons.append("The DOCX has no rendered page preview available for visual review.")
    if gate_reasons:
        goal_status = "needs_review"
        limitations = _clean_strings([*limitations, *gate_reasons], limit=8, max_chars=1_200)

    base.update(
        {
            "review_status": "reviewed" if goal_status != "needs_review" else "needs_attention",
            "direct_answer": direct_answer,
            "key_observations": key_observations,
            "evidence": evidence,
            "limitations": limitations,
            "goal_status": goal_status,
            "next_step": str(reviewed.get("next_step") or "").strip()[:2_000],
        }
    )
    return base


def result_digest_completes_action(result_digest: dict[str, Any] | None) -> bool:
    digest = result_digest if isinstance(result_digest, dict) else {}
    return bool(
        str(digest.get("goal_status") or "").strip().lower() == "met"
        and str(digest.get("direct_answer") or "").strip()
        and list(digest.get("evidence") or [])
    )


def format_result_digest_for_chat(result_digest: dict[str, Any] | None) -> str:
    digest = result_digest if isinstance(result_digest, dict) else {}
    direct_answer = str(digest.get("direct_answer") or "").strip()
    goal_status = str(digest.get("goal_status") or "needs_review").strip().lower()
    labels = {
        "met": "Completed",
        "partially_met": "Partially completed",
        "not_met": "Not completed",
        "needs_review": "Needs result review",
    }
    lines = [f"{labels.get(goal_status, 'Needs result review')} after reading the actual outputs."]
    if direct_answer:
        lines.append(direct_answer)
    observations = _clean_strings(digest.get("key_observations"), limit=8, max_chars=1_200)
    if observations:
        lines.append("Key observations:")
        lines.extend(f"- {item}" for item in observations)
    limitations = _clean_strings(digest.get("limitations"), limit=8, max_chars=1_200)
    if limitations:
        lines.append("Limitations / unfinished work:")
        lines.extend(f"- {item}" for item in limitations)
    next_step = str(digest.get("next_step") or "").strip()
    if next_step:
        lines.append(f"Next step: {next_step}")
    return "\n".join(lines).strip()
