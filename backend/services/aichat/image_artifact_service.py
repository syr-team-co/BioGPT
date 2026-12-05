from __future__ import annotations

import hashlib
import base64
import io
import json
import mimetypes
import os
import shutil
import textwrap
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from backend.services.shared.openai_client_service import resolve_openai_route

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_STORE_PATH = _PROJECT_ROOT / "instance" / "aichat_image_artifacts.json"
_FILES_ROOT = _PROJECT_ROOT / "files"


def _artifact_file_to_local_path(file_path: str) -> Path:
    normalized = normalize_artifact_path(file_path)
    if normalized.startswith("/files/"):
        return (_PROJECT_ROOT / normalized.lstrip("/")).resolve()
    return Path(normalized).resolve()


def _image_data_url_for_vlm(path: Path) -> str:
    if not path.exists() or not path.is_file():
        return ""
    suffix = path.suffix.lower()
    if suffix == ".svg":
        return ""
    try:
        from PIL import Image

        image = Image.open(path)
        image.thumbnail((1600, 1600))
        if image.mode not in {"RGB", "L"}:
            image = image.convert("RGB")
        buffer = io.BytesIO()
        image.save(buffer, format="JPEG", quality=86, optimize=True)
        raw = buffer.getvalue()
        return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
    except Exception:
        try:
            if path.stat().st_size > 5 * 1024 * 1024:
                return ""
            mime_type = mimetypes.guess_type(path.name)[0] or "image/png"
            raw = path.read_bytes()
            return f"data:{mime_type};base64," + base64.b64encode(raw).decode("ascii")
        except Exception:
            return ""


def _public_url_for_local_file(path: Path) -> str:
    try:
        rel = path.resolve().relative_to(_FILES_ROOT.resolve()).as_posix()
        return f"/file/files/{rel}"
    except Exception:
        return str(path)


def _safe_region(region: Any) -> dict[str, float] | None:
    if not isinstance(region, dict):
        return None
    try:
        x = max(0.0, min(1.0, float(region.get("x", 0))))
        y = max(0.0, min(1.0, float(region.get("y", 0))))
        width = max(0.0, min(1.0 - x, float(region.get("width", 0))))
        height = max(0.0, min(1.0 - y, float(region.get("height", 0))))
    except Exception:
        return None
    if width <= 0 or height <= 0:
        return None
    return {"x": x, "y": y, "width": width, "height": height}


def _safe_int(value: Any, default: int = 1) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _now_iso() -> str:
    return datetime.now().isoformat()


def _completion_choice_text(completion: Any) -> str:
    try:
        choices = getattr(completion, "choices", None)
        if choices is None and isinstance(completion, dict):
            choices = completion.get("choices")
        if not choices:
            return ""
        first = choices[0]
        if isinstance(first, dict):
            message = first.get("message") or {}
            return str(message.get("content") or "")
        message = getattr(first, "message", None)
        if message is not None:
            return str(getattr(message, "content", None) or "")
    except Exception:
        return ""
    return ""


def _build_fig_notes(
    *,
    existing: dict[str, Any] | None = None,
    input_prompt: str = "",
    generated_code: str = "",
    figure_summary: str = "",
    expression: str = "",
    source_image_id: str | None = None,
    edit_prompt: str = "",
    edit_mode: str = "",
    overwrite: bool = False,
) -> dict[str, Any]:
    current = dict(existing or {})
    now = _now_iso()
    if input_prompt:
        current["input"] = input_prompt
    if generated_code:
        current["code"] = generated_code
    if figure_summary:
        current["figure_information"] = figure_summary
    if expression:
        current["expression"] = expression
    current.setdefault("input", "")
    current.setdefault("code", "")
    current.setdefault("figure_information", "")
    current.setdefault("expression", "")
    current.setdefault("created_at", now)
    current["updated_at"] = now

    if edit_prompt or source_image_id:
        edits = current.get("edits") if isinstance(current.get("edits"), list) else []
        edits.append(
            {
                "source_image_id": source_image_id,
                "prompt": edit_prompt,
                "mode": edit_mode or "new_version",
                "overwrite": bool(overwrite),
                "created_at": now,
            }
        )
        current["edits"] = edits
    return current


def fig_notes_to_markdown(fig_notes: dict[str, Any] | None) -> str:
    if not isinstance(fig_notes, dict):
        return ""
    parts = ["# Fig Notes"]
    if fig_notes.get("input"):
        parts.append("## Input\n" + str(fig_notes.get("input") or "").strip())
    if fig_notes.get("figure_information"):
        parts.append("## What The Figure Shows\n" + str(fig_notes.get("figure_information") or "").strip())
    if fig_notes.get("expression"):
        parts.append("## Expression / Interpretation\n" + str(fig_notes.get("expression") or "").strip())
    if fig_notes.get("code"):
        parts.append("## Code\n```text\n" + str(fig_notes.get("code") or "").strip() + "\n```")
    edits = fig_notes.get("edits") if isinstance(fig_notes.get("edits"), list) else []
    if edits:
        lines = []
        for item in edits[-8:]:
            if not isinstance(item, dict):
                continue
            prompt = str(item.get("prompt") or "").strip()
            mode = str(item.get("mode") or "").strip() or "edit"
            source = str(item.get("source_image_id") or "").strip()
            lines.append(f"- {mode}: {prompt or '(no prompt)'}" + (f" (source: {source})" if source else ""))
        if lines:
            parts.append("## Edit History\n" + "\n".join(lines))
    return "\n\n".join(part for part in parts if part.strip()).strip()


def _read_store() -> dict[str, Any]:
    if not _STORE_PATH.exists():
        return {"schema_version": 1, "artifacts": []}
    try:
        payload = json.loads(_STORE_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"schema_version": 1, "artifacts": []}
    if not isinstance(payload, dict):
        return {"schema_version": 1, "artifacts": []}
    if not isinstance(payload.get("artifacts"), list):
        payload["artifacts"] = []
    payload.setdefault("schema_version", 1)
    return payload


def _write_store(payload: dict[str, Any]) -> None:
    _STORE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = _STORE_PATH.parent / f"{_STORE_PATH.name}.{uuid.uuid4().hex}.tmp"
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp_path), str(_STORE_PATH))


def normalize_artifact_path(value: str) -> str:
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return ""
    if text.startswith("http://") or text.startswith("https://"):
        parsed = urlparse(text)
        path = unquote(parsed.path or "")
        marker = "/file/files/"
        if marker in path:
            tail = path.split(marker, 1)[1].strip("/")
            return f"/files/{tail}"
        return text
    marker = "/file/files/"
    if marker in text:
        tail = text.split(marker, 1)[1].strip("/")
        return f"/files/{tail}"
    if "/files/" in text:
        tail = text.split("/files/", 1)[1].strip("/")
        return f"/files/{tail}"
    if text in {"/app/files", "/workspace/files"}:
        return "/files"
    try:
        return str(Path(text).resolve()).replace("\\", "/") if os.path.isabs(text) else text
    except Exception:
        return text


def artifact_id_for_path(path: str) -> str:
    normalized = normalize_artifact_path(path)
    return hashlib.sha1(normalized.encode("utf-8", errors="ignore")).hexdigest()[:16]


def register_image_artifacts(
    *,
    chat_id: str | int,
    image_paths: list[str],
    source_message_id: int | None = None,
    prompt: str = "",
    generated_code: str = "",
    execution_log: str = "",
    working_dir: str = "",
    parent_image_id: str | None = None,
    figure_summary: str = "",
    expression: str = "",
) -> list[dict[str, Any]]:
    payload = _read_store()
    rows = [row for row in payload.get("artifacts") or [] if isinstance(row, dict)]
    by_id = {str(row.get("image_id") or ""): row for row in rows}
    saved: list[dict[str, Any]] = []
    now = _now_iso()

    for raw_path in image_paths or []:
        normalized_path = normalize_artifact_path(raw_path)
        if not normalized_path:
            continue
        image_id = artifact_id_for_path(normalized_path)
        current = dict(by_id.get(image_id) or {})
        current.update(
            {
                "image_id": image_id,
                "chat_id": int(chat_id) if str(chat_id).isdigit() else str(chat_id),
                "file_path": normalized_path,
                "source_url": raw_path,
                "source_message_id": source_message_id,
                "prompt": prompt,
                "generated_code": generated_code,
                "execution_log": execution_log,
                "working_dir": working_dir,
                "parent_image_id": parent_image_id or current.get("parent_image_id") or None,
                "updated_at": now,
            }
        )
        current.setdefault("created_at", now)
        current.setdefault("version", 1)
        current.setdefault("annotations", [])
        current["fig_notes"] = _build_fig_notes(
            existing=current.get("fig_notes") if isinstance(current.get("fig_notes"), dict) else None,
            input_prompt=prompt,
            generated_code=generated_code,
            figure_summary=figure_summary,
            expression=expression,
        )
        current["fig_notes_markdown"] = fig_notes_to_markdown(current["fig_notes"])
        by_id[image_id] = current
        saved.append(current)

    payload["artifacts"] = sorted(by_id.values(), key=lambda row: str(row.get("updated_at") or ""), reverse=True)
    _write_store(payload)
    return saved


def get_artifact_by_path(path: str) -> dict[str, Any] | None:
    image_id = artifact_id_for_path(path)
    for row in _read_store().get("artifacts") or []:
        if isinstance(row, dict) and str(row.get("image_id") or "") == image_id:
            return row
    return None


def get_artifact_by_id(image_id: str) -> dict[str, Any] | None:
    target = str(image_id or "").strip()
    if not target:
        return None
    for row in _read_store().get("artifacts") or []:
        if isinstance(row, dict) and str(row.get("image_id") or "") == target:
            return row
    return None


def list_artifacts_for_chat(chat_id: str | int) -> list[dict[str, Any]]:
    target = str(chat_id or "").strip()
    if not target:
        return []
    rows = [
        row
        for row in _read_store().get("artifacts") or []
        if isinstance(row, dict) and str(row.get("chat_id") or "") == target
    ]
    return sorted(rows, key=lambda row: str(row.get("updated_at") or row.get("created_at") or ""), reverse=True)


def append_artifact_annotation(image_id: str, annotation: dict[str, Any]) -> dict[str, Any] | None:
    target = str(image_id or "").strip()
    if not target or not isinstance(annotation, dict):
        return None
    payload = _read_store()
    rows = [row for row in payload.get("artifacts") or [] if isinstance(row, dict)]
    now = _now_iso()
    for row in rows:
        if str(row.get("image_id") or "") != target:
            continue
        annotations = row.get("annotations") if isinstance(row.get("annotations"), list) else []
        next_annotation = {
            "annotation_id": str(annotation.get("annotation_id") or uuid.uuid4().hex[:12]),
            "type": str(annotation.get("type") or "rect"),
            "region": annotation.get("region") or {},
            "note": str(annotation.get("note") or ""),
            "created_at": now,
        }
        annotations.append(next_annotation)
        row["annotations"] = annotations
        row["updated_at"] = now
        payload["artifacts"] = rows
        _write_store(payload)
        return row
    return None


def create_image_edit_version(
    image_id: str,
    *,
    prompt: str = "",
    annotation: dict[str, Any] | None = None,
    overwrite: bool = False,
) -> dict[str, Any] | None:
    parent = get_artifact_by_id(image_id)
    if not parent:
        return None

    source_path = _artifact_file_to_local_path(str(parent.get("file_path") or parent.get("source_url") or ""))
    if not source_path.exists() or not source_path.is_file():
        raise FileNotFoundError(f"Source image not found: {source_path}")

    suffix = source_path.suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tiff", ".gif"}:
        raise ValueError("Only raster image artifacts can create local edit versions")

    edit_dir = _FILES_ROOT / "aichat_edits"
    edit_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_path = edit_dir / f"{source_path.stem}_edit_{stamp}_{uuid.uuid4().hex[:6]}.png"

    region = _safe_region((annotation or {}).get("region") if isinstance(annotation, dict) else None)
    note = str((annotation or {}).get("note") or prompt or "Requested edit").strip()

    try:
        from PIL import Image, ImageDraw, ImageFont

        image = Image.open(source_path).convert("RGBA")
        overlay = Image.new("RGBA", image.size, (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        width, height = image.size
        if region:
            x0 = int(region["x"] * width)
            y0 = int(region["y"] * height)
            x1 = int((region["x"] + region["width"]) * width)
            y1 = int((region["y"] + region["height"]) * height)
        else:
            pad_x = max(12, int(width * 0.04))
            pad_y = max(12, int(height * 0.04))
            x0, y0, x1, y1 = pad_x, pad_y, width - pad_x, height - pad_y
            region = {"x": x0 / width, "y": y0 / height, "width": (x1 - x0) / width, "height": (y1 - y0) / height}

        line_width = max(3, int(min(width, height) * 0.008))
        draw.rectangle((x0, y0, x1, y1), fill=(22, 119, 255, 42), outline=(22, 119, 255, 255), width=line_width)
        label = "Edit region"
        if note:
            label = " ".join(textwrap.wrap(note, width=42)[:2])
        try:
            font = ImageFont.truetype("DejaVuSans.ttf", max(13, int(min(width, height) * 0.035)))
        except Exception:
            font = ImageFont.load_default()
        text_bbox = draw.textbbox((0, 0), label, font=font)
        text_w = text_bbox[2] - text_bbox[0]
        text_h = text_bbox[3] - text_bbox[1]
        label_x = max(0, min(x0, width - text_w - 16))
        label_y = max(0, y0 - text_h - 14)
        draw.rounded_rectangle((label_x, label_y, label_x + text_w + 12, label_y + text_h + 10), radius=6, fill=(15, 23, 42, 218))
        draw.text((label_x + 6, label_y + 5), label, fill=(255, 255, 255, 255), font=font)
        Image.alpha_composite(image, overlay).convert("RGB").save(output_path, format="PNG")
    except Exception:
        shutil.copyfile(source_path, output_path)

    parent_version = _safe_int(parent.get("version"), 1)
    artifact_rows = register_image_artifacts(
        chat_id=parent.get("chat_id") or "",
        image_paths=[str(output_path)],
        source_message_id=parent.get("source_message_id"),
        prompt=prompt or note,
        generated_code=parent.get("generated_code") or "",
        execution_log=(parent.get("execution_log") or "") + "\n\n=== Image Edit Version ===\nLocal edit version created from selected region.",
        working_dir=parent.get("working_dir") or "",
        parent_image_id=str(parent.get("image_id") or image_id),
        figure_summary=str((parent.get("fig_notes") or {}).get("figure_information") or ""),
        expression=str((parent.get("fig_notes") or {}).get("expression") or ""),
    )
    if not artifact_rows:
        return None
    child = artifact_rows[0]
    child["version"] = parent_version + 1
    child["public_url"] = _public_url_for_local_file(output_path)
    child["edit_metadata"] = {
        "mode": "local_overlay_fallback",
        "source_image_id": str(parent.get("image_id") or image_id),
        "requested_prompt": prompt or note,
        "has_region": bool(region),
        "overwrite_requested": bool(overwrite),
        "created_at": _now_iso(),
    }
    child["fig_notes"] = _build_fig_notes(
        existing=parent.get("fig_notes") if isinstance(parent.get("fig_notes"), dict) else None,
        input_prompt=str(parent.get("prompt") or ""),
        generated_code=str(parent.get("generated_code") or ""),
        figure_summary=str((parent.get("fig_notes") or {}).get("figure_information") or ""),
        expression=str((parent.get("fig_notes") or {}).get("expression") or ""),
        source_image_id=str(parent.get("image_id") or image_id),
        edit_prompt=prompt or note,
        edit_mode="overwrite" if overwrite else "new_version",
        overwrite=overwrite,
    )
    child["fig_notes_markdown"] = fig_notes_to_markdown(child["fig_notes"])
    if region:
        child["annotations"] = [
            {
                "annotation_id": uuid.uuid4().hex[:12],
                "type": "rect",
                "region": region,
                "note": note,
                "created_at": _now_iso(),
            }
        ]
        payload = _read_store()
        rows = [row for row in payload.get("artifacts") or [] if isinstance(row, dict)]
        for row in rows:
            if str(row.get("image_id") or "") == str(child.get("image_id") or ""):
                row.update(child)
                break
        if overwrite:
            try:
                shutil.copyfile(output_path, source_path)
                for row in rows:
                    if str(row.get("image_id") or "") == str(parent.get("image_id") or image_id):
                        row.update(
                            {
                                "updated_at": _now_iso(),
                                "version": parent_version + 1,
                                "edit_metadata": child.get("edit_metadata") or {},
                                "fig_notes": child.get("fig_notes") or {},
                                "fig_notes_markdown": child.get("fig_notes_markdown") or "",
                            }
                        )
                        break
            except Exception:
                pass
        payload["artifacts"] = rows
        _write_store(payload)
    else:
        payload = _read_store()
        rows = [row for row in payload.get("artifacts") or [] if isinstance(row, dict)]
        for row in rows:
            if str(row.get("image_id") or "") == str(child.get("image_id") or ""):
                row.update(child)
                break
        if overwrite:
            try:
                shutil.copyfile(output_path, source_path)
                for row in rows:
                    if str(row.get("image_id") or "") == str(parent.get("image_id") or image_id):
                        row.update(
                            {
                                "updated_at": _now_iso(),
                                "version": parent_version + 1,
                                "edit_metadata": child.get("edit_metadata") or {},
                                "fig_notes": child.get("fig_notes") or {},
                                "fig_notes_markdown": child.get("fig_notes_markdown") or "",
                            }
                        )
                        break
            except Exception:
                pass
        payload["artifacts"] = rows
        _write_store(payload)

    if overwrite:
        refreshed_parent = get_artifact_by_id(str(parent.get("image_id") or image_id))
        return refreshed_parent or child
    return child


def _relative_files_path(path: Path) -> Path | None:
    try:
        return path.resolve().relative_to(_FILES_ROOT.resolve())
    except Exception:
        return None


def _candidate_script_dirs_for_image(path: Path) -> list[Path]:
    rel = _relative_files_path(path)
    if rel is None:
        return []
    parts = rel.parts
    candidates: list[Path] = []
    if len(parts) >= 4 and parts[1] == "outputs":
        project = parts[0]
        analysis = parts[2]
        candidates.append(_FILES_ROOT / project / "logs" / analysis)
    if len(parts) >= 3:
        project = parts[0]
        candidates.append(_FILES_ROOT / project / "logs")
    return [item for item in candidates if item.exists()]


def _extract_relevant_python_snippet(script_path: Path, image_name: str) -> str:
    try:
        lines = script_path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except Exception:
        return ""
    matches = [idx for idx, line in enumerate(lines) if image_name in line]
    if not matches:
        return ""
    match = matches[0]
    start = match
    while start > 0:
        prev = lines[start - 1]
        if start < match - 24:
            break
        if not prev.strip() and start < match - 1:
            break
        if prev.startswith("# ---------") and start < match:
            break
        start -= 1
    end = match + 1
    while end < len(lines):
        cur = lines[end]
        if end > match + 36:
            break
        if not cur.strip() and end > match + 4:
            break
        if cur.startswith("# ---------") and end > match:
            break
        end += 1
    snippet = "\n".join(lines[start:end]).strip()
    if not snippet:
        return ""
    return f"# Source: {script_path.relative_to(_PROJECT_ROOT)}\n{snippet}"


def infer_generated_code_for_image(path: str | Path) -> str:
    local_path = _artifact_file_to_local_path(str(path))
    image_name = local_path.name
    if not image_name:
        return ""
    script_dirs = _candidate_script_dirs_for_image(local_path)
    scripts: list[Path] = []
    for script_dir in script_dirs:
        scripts.extend(sorted(script_dir.glob("step_*.py")))
        scripts.extend(sorted(script_dir.glob("*.py")))
    seen: set[str] = set()
    for script in scripts:
        key = str(script.resolve())
        if key in seen or not script.is_file():
            continue
        seen.add(key)
        snippet = _extract_relevant_python_snippet(script, image_name)
        if snippet:
            return snippet
    return ""


def ensure_artifact_for_path(path: str, *, working_dir: str = "", chat_id: str | int = "") -> dict[str, Any] | None:
    row = get_artifact_by_path(path)
    generated_code = str((row or {}).get("generated_code") or "")
    if row and generated_code.strip():
        if not str(row.get("fig_notes_markdown") or "").strip():
            payload = _read_store()
            rows = [item for item in payload.get("artifacts") or [] if isinstance(item, dict)]
            now = _now_iso()
            target = str(row.get("image_id") or artifact_id_for_path(path))
            for item in rows:
                if str(item.get("image_id") or "") == target:
                    item["fig_notes"] = _build_fig_notes(
                        existing=item.get("fig_notes") if isinstance(item.get("fig_notes"), dict) else None,
                        input_prompt=str(item.get("prompt") or ""),
                        generated_code=generated_code,
                    )
                    item["fig_notes_markdown"] = fig_notes_to_markdown(item["fig_notes"])
                    item["updated_at"] = now
                    row = item
                    break
            payload["artifacts"] = rows
            _write_store(payload)
        return row
    inferred_code = infer_generated_code_for_image(path)
    if not inferred_code and row:
        return row
    if not inferred_code:
        return None
    if row:
        payload = _read_store()
        rows = [item for item in payload.get("artifacts") or [] if isinstance(item, dict)]
        now = _now_iso()
        target = str(row.get("image_id") or artifact_id_for_path(path))
        for item in rows:
            if str(item.get("image_id") or "") == target:
                item["generated_code"] = inferred_code
                item["working_dir"] = item.get("working_dir") or working_dir
                item["fig_notes"] = _build_fig_notes(
                    existing=item.get("fig_notes") if isinstance(item.get("fig_notes"), dict) else None,
                    input_prompt=str(item.get("prompt") or ""),
                    generated_code=inferred_code,
                )
                item["fig_notes_markdown"] = fig_notes_to_markdown(item["fig_notes"])
                item["updated_at"] = now
                row = item
                break
        payload["artifacts"] = rows
        _write_store(payload)
        return row
    registered = register_image_artifacts(
        chat_id=chat_id,
        image_paths=[path],
        prompt="Auto-detected from nearby analysis script.",
        generated_code=inferred_code,
        execution_log="Generated code was backfilled from nearby logs because the image was discovered from disk.",
        working_dir=working_dir,
    )
    return registered[0] if registered else None


def infer_fig_notes_for_artifact(
    image_id: str,
    *,
    user_hint: str = "",
    force: bool = False,
) -> dict[str, Any] | None:
    row = get_artifact_by_id(image_id)
    if not row:
        return None
    file_path = str(row.get("file_path") or row.get("source_url") or "")
    local_path = _artifact_file_to_local_path(file_path)
    if not local_path.exists() or not local_path.is_file():
        return row

    row = ensure_artifact_for_path(
        file_path or str(local_path),
        working_dir=str(row.get("working_dir") or local_path.parent),
        chat_id=row.get("chat_id") or "file_manager",
    ) or row
    has_notes = bool(str(row.get("fig_notes_markdown") or "").strip())
    has_code = bool(str(row.get("generated_code") or "").strip())
    if has_notes and has_code and not force:
        return row

    generated_code = str(row.get("generated_code") or "").strip() or infer_generated_code_for_image(local_path)
    data_url = _image_data_url_for_vlm(local_path)
    if not data_url:
        fallback_summary = (
            "Fig Notes were inferred from the file path because image vision was unavailable.\n\n"
            f"Image path: {file_path or local_path.as_posix()}\n"
            f"Nearby generated code: {'found' if generated_code else 'not found'}."
        )
    else:
        try:
            route = resolve_openai_route("worker", fallback_model="gpt-5-mini")
            if not route.get("has_api_key"):
                raise RuntimeError("Worker model route has no API key")
            client = route.get("client")
            model = str(route.get("model") or "gpt-5-mini")
            prompt = (
                "You are reconstructing Fig Notes for a bioinformatics image artifact.\n"
                "Use the image, file path, optional nearby generated code, and user hint. "
                "Return concise Markdown with sections: Input/Provenance, What The Figure Shows, "
                "Likely Code Or Workflow, Interpretation, Uncertainty.\n\n"
                f"Image path: {file_path or local_path.as_posix()}\n"
                f"Working directory: {row.get('working_dir') or local_path.parent}\n"
                f"User hint: {user_hint or '(none)'}\n\n"
                f"Nearby/generated code:\n{generated_code or '(not found)'}"
            )
            completion = client.chat.completions.create(
                model=model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {"type": "image_url", "image_url": {"url": data_url}},
                        ],
                    }
                ],
                temperature=0.2,
            )
            fallback_summary = _completion_choice_text(completion).strip()
            if not fallback_summary:
                fallback_summary = "VLM returned no content; Fig Notes could not be inferred from the image."
        except Exception as exc:
            fallback_summary = (
                "Fig Notes inference attempted but the worker VLM route failed.\n\n"
                f"Image path: {file_path or local_path.as_posix()}\n"
                f"Error: {exc}\n"
                f"Nearby generated code: {'found' if generated_code else 'not found'}."
            )

    payload = _read_store()
    rows = [item for item in payload.get("artifacts") or [] if isinstance(item, dict)]
    target = str(row.get("image_id") or image_id)
    now = _now_iso()
    for item in rows:
        if str(item.get("image_id") or "") != target:
            continue
        if generated_code:
            item["generated_code"] = generated_code
        item["fig_notes"] = _build_fig_notes(
            existing=item.get("fig_notes") if isinstance(item.get("fig_notes"), dict) else None,
            input_prompt=str(item.get("prompt") or user_hint or ""),
            generated_code=generated_code,
            figure_summary=fallback_summary,
            expression=fallback_summary,
        )
        item["fig_notes"]["updated_from"] = "vlm_path_inference"
        item["fig_notes_markdown"] = fallback_summary if fallback_summary.lstrip().startswith("#") else fig_notes_to_markdown(item["fig_notes"])
        item["execution_log"] = (str(item.get("execution_log") or "").rstrip() + "\n\n=== Fig Notes Inference ===\nUsed path/code/VLM fallback to reconstruct image context.").strip()
        item["updated_at"] = now
        row = item
        break
    payload["artifacts"] = rows
    _write_store(payload)
    return row


def save_fig_notes_for_path(
    path: str,
    *,
    fig_notes_markdown: str,
    working_dir: str = "",
    chat_id: str | int = "file_manager",
) -> dict[str, Any] | None:
    row = ensure_artifact_for_path(path, working_dir=working_dir, chat_id=chat_id)
    if row is None:
        registered = register_image_artifacts(
            chat_id=chat_id,
            image_paths=[path],
            prompt="Registered from File Manager.",
            generated_code="",
            execution_log="Fig Notes were edited from File Manager.",
            working_dir=working_dir,
        )
        row = registered[0] if registered else None
    if row is None:
        return None

    payload = _read_store()
    rows = [item for item in payload.get("artifacts") or [] if isinstance(item, dict)]
    target = str(row.get("image_id") or artifact_id_for_path(path))
    now = _now_iso()
    for item in rows:
        if str(item.get("image_id") or "") != target:
            continue
        fig_notes = item.get("fig_notes") if isinstance(item.get("fig_notes"), dict) else {}
        fig_notes = _build_fig_notes(existing=fig_notes)
        fig_notes["manual_markdown"] = str(fig_notes_markdown or "")
        fig_notes["updated_from"] = "file_manager"
        fig_notes["updated_at"] = now
        item["fig_notes"] = fig_notes
        item["fig_notes_markdown"] = str(fig_notes_markdown or "")
        item["updated_at"] = now
        row = item
        break
    payload["artifacts"] = rows
    _write_store(payload)
    return row


def public_artifact_payload(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(row, dict):
        return None
    return {
        "imageId": row.get("image_id"),
        "chatId": row.get("chat_id"),
        "filePath": row.get("file_path"),
        "sourceMessageId": row.get("source_message_id"),
        "prompt": row.get("prompt") or "",
        "generatedCode": row.get("generated_code") or "",
        "executionLog": row.get("execution_log") or "",
        "workingDir": row.get("working_dir") or "",
        "parentImageId": row.get("parent_image_id"),
        "version": row.get("version") or 1,
        "createdAt": row.get("created_at"),
        "updatedAt": row.get("updated_at"),
        "annotations": row.get("annotations") or [],
        "editMetadata": row.get("edit_metadata") or {},
        "figNotes": row.get("fig_notes") or {},
        "figNotesMarkdown": row.get("fig_notes_markdown") or fig_notes_to_markdown(row.get("fig_notes")),
        "publicUrl": row.get("public_url") or _public_url_for_local_file(_artifact_file_to_local_path(str(row.get("file_path") or ""))),
    }
