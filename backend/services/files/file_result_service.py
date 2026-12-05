from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote

import chardet
import pandas as pd
from flask import abort, jsonify, send_file

from app_config import CONFIG
from backend.repositories import user_path_repository
from backend.services.aichat.image_artifact_service import (
    ensure_artifact_for_path,
    public_artifact_payload,
)
from backend.services.files.file_meta_registry_service import (
    get_file_bundle_by_path,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from util import final_data, process_xlsx

BASE_DIR = str(Path(__file__).resolve().parents[3])
FILES_DIR = os.path.join(BASE_DIR, "files")
LOGS_DIR = os.path.join(BASE_DIR, "logs")
FILE_URL_PREFIX = CONFIG.file_base_url
logger = get_logger(__name__)

# Simple in-process cache for picture list scans (avoids repeated os.walk on every AI reply)
_PICTURELIST_CACHE: dict[str, tuple[float, list]] = {}
_CSV_RESULT_CACHE: dict[str, tuple[float, dict]] = {}
_RESULT_SCAN_TTL = 30.0  # seconds
_PICTURELIST_TTL = _RESULT_SCAN_TTL
_NOTEBOOK_MAX_BYTES = 30 * 1024 * 1024
_NOTEBOOK_MAX_CELLS = 1000
_NOTEBOOK_MAX_SOURCE_CHARS = 200_000
_NOTEBOOK_MAX_OUTPUT_CHARS = 300_000
_NOTEBOOK_MAX_IMAGE_BASE64_CHARS = 8 * 1024 * 1024
_DOCX_PREVIEW_MAX_BYTES = 200 * 1024 * 1024
_DOCX_PREVIEW_TIMEOUT_SECONDS = 120
_DOCX_PREVIEW_LOCK = threading.RLock()


def _is_windows_abs_path(value: str) -> bool:
    text = str(value or "").strip()
    return bool(re.match(r"^[a-zA-Z]:[\\/]", text))


def _windows_to_wsl_path(path: str) -> str:
    text = str(path or "").strip()
    match = re.match(r"^([a-zA-Z]):[\\/](.*)$", text)
    if not match:
        return text
    drive, rest = match.groups()
    rest_wsl = rest.replace("\\", "/")
    return f"/mnt/{drive.lower()}/{rest_wsl}"


def _container_files_to_host_path(path: str) -> str:
    text = str(path or "").strip().replace("\\", "/")
    match = re.match(r"^/(?:app|workspace)/files(?:/(.*))?$", text)
    if not match:
        return str(path or "").strip()
    suffix = str(match.group(1) or "").strip("/")
    if not suffix:
        return FILES_DIR
    return os.path.join(FILES_DIR, *[part for part in suffix.split("/") if part])


def _to_local_host_path(path: str) -> str:
    text = str(path or "").strip()
    if not text:
        return text
    container_resolved = _container_files_to_host_path(text)
    if container_resolved != text:
        return container_resolved
    if _is_windows_abs_path(text):
        return _windows_to_wsl_path(text)
    if text.startswith("./"):
        return os.path.join(BASE_DIR, text[2:])
    return text


def _log_info(*parts):
    logger.info(to_log_message(*parts))


def _log_warning(*parts):
    logger.warning(to_log_message(*parts))


def get_fault_file_path_by_username(username: str):
    value = user_path_repository.get_default_file_path(username)
    text = str(value or "").strip()
    return _to_local_host_path(text) or FILES_DIR


def detect_file_encoding(file_path: str) -> str:
    with open(file_path, "rb") as f:
        rawdata = f.read(10000)
    result = chardet.detect(rawdata)
    return result["encoding"] or "utf-8"


def with_public_url(path_str: str) -> str:
    if not path_str:
        return path_str

    prefix = str(FILE_URL_PREFIX or "").strip()
    if not prefix:
        prefix = f"http://{CONFIG.backend_host}:{CONFIG.backend_port}/file/files/"
    if not prefix.endswith("/"):
        prefix += "/"

    def _norm(v: str) -> str:
        s = str(v or "").replace("\\", "/")
        while "/./" in s:
            s = s.replace("/./", "/")
        return s

    files_root = _norm(os.path.abspath(FILES_DIR)).rstrip("/")
    raw = _norm(path_str)
    candidates: list[str] = [raw]

    try:
        if os.path.isabs(path_str) or _is_windows_abs_path(path_str):
            candidates.append(_norm(os.path.abspath(path_str)))
        else:
            candidates.append(_norm(os.path.abspath(os.path.join(BASE_DIR, path_str))))
    except Exception:
        pass

    try:
        candidates.append(_norm(os.path.normpath(path_str)))
    except Exception:
        pass

    for candidate in candidates:
        if candidate == files_root:
            return prefix
        if candidate.startswith(files_root + "/"):
            tail = candidate[len(files_root) + 1 :]
            return prefix + quote(tail, safe="/")

    marker = "/files/"
    for candidate in candidates:
        idx = candidate.lower().find(marker)
        if idx >= 0:
            tail = candidate[idx + len(marker) :].lstrip("/")
            if tail:
                return prefix + quote(tail, safe="/")

    if raw.startswith("./files/"):
        tail = raw[len("./files/") :]
        return prefix + quote(tail, safe="/")

    return path_str


def serve_public_file_impl(subpath: str):
    base = Path(FILES_DIR).resolve()
    # Retain the lexical path for MapCore's no-symlink/control-path validation.
    # Check containment too, before any indexing side effects.
    target = (base / subpath).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        abort(403)
    _inspect_preview_read(str(base / subpath))
    if not target.exists() or not target.is_file():
        abort(404)
    response = send_file(str(target))
    if target.suffix.lower() in {".html", ".htm"}:
        response.headers["Content-Security-Policy"] = (
            "sandbox; default-src 'none'; script-src 'none'; connect-src 'none'; "
            "form-action 'none'; base-uri 'none'; img-src data: blob:; "
            "style-src 'unsafe-inline'; font-src data:"
        )
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _inspect_preview_read(path: str):
    from backend.services.files.managed_file_gateway import inspect_for_read
    from backend.services.mapcore.store import MapCoreConflict
    try:
        inspect_for_read(path)
    except ValueError as exc:
        abort(403, description=str(exc))
    except (OSError, MapCoreConflict) as exc:
        abort(409, description=str(exc))


def _resolve_docx_preview_source(path: str) -> Path:
    source = Path(_to_local_host_path(path)).expanduser().resolve()
    files_root = Path(FILES_DIR).resolve()
    try:
        source.relative_to(files_root)
    except ValueError as exc:
        raise PermissionError("Word preview is limited to the project files workspace") from exc
    if not source.is_file():
        raise FileNotFoundError("Word document not found")
    if source.suffix.lower() != ".docx":
        raise ValueError("Word preview only supports .docx files")
    if source.stat().st_size > _DOCX_PREVIEW_MAX_BYTES:
        raise ValueError("Word document is too large to preview")
    return source


def _ensure_docx_pdf_preview(path: str) -> Path:
    source = _resolve_docx_preview_source(path)
    stat = source.stat()
    cache_key = hashlib.sha256(
        f"{source}:{stat.st_size}:{stat.st_mtime_ns}".encode("utf-8")
    ).hexdigest()
    cache_root = Path(tempfile.gettempdir()) / "syrbiogpt-docx-preview"
    cache_root.mkdir(parents=True, exist_ok=True)
    cached_pdf = cache_root / f"{cache_key}.pdf"
    if cached_pdf.is_file() and cached_pdf.stat().st_size > 0:
        return cached_pdf

    executable = shutil.which("libreoffice") or shutil.which("soffice")
    if not executable:
        raise RuntimeError("LibreOffice is unavailable on the backend")

    with _DOCX_PREVIEW_LOCK:
        if cached_pdf.is_file() and cached_pdf.stat().st_size > 0:
            return cached_pdf
        with tempfile.TemporaryDirectory(
            prefix="convert-",
            dir=str(cache_root),
        ) as temporary_dir:
            conversion_root = Path(temporary_dir)
            output_dir = conversion_root / "output"
            profile_dir = conversion_root / "libreoffice-profile"
            output_dir.mkdir(parents=True, exist_ok=True)
            profile_dir.mkdir(parents=True, exist_ok=True)
            command = [
                executable,
                "--headless",
                f"-env:UserInstallation={profile_dir.resolve().as_uri()}",
                "--convert-to",
                "pdf",
                "--outdir",
                str(output_dir),
                str(source),
            ]
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=_DOCX_PREVIEW_TIMEOUT_SECONDS,
                check=False,
            )
            generated_pdf = output_dir / f"{source.stem}.pdf"
            if completed.returncode != 0 or not generated_pdf.is_file():
                detail = str(completed.stderr or completed.stdout or "").strip()[:1000]
                raise RuntimeError(
                    "LibreOffice could not render this Word document"
                    + (f": {detail}" if detail else "")
                )
            if generated_pdf.stat().st_size <= 0:
                raise RuntimeError("LibreOffice produced an empty Word preview")
            os.replace(generated_pdf, cached_pdf)
    return cached_pdf


def serve_docx_preview_impl(path: str | None):
    if not path:
        abort(400)
    _inspect_preview_read(_to_local_host_path(path))
    try:
        source = _resolve_docx_preview_source(path)
        preview_pdf = _ensure_docx_pdf_preview(path)
    except PermissionError:
        abort(403)
    except FileNotFoundError:
        abort(404)
    except ValueError:
        abort(415)
    response = send_file(
        str(preview_pdf),
        mimetype="application/pdf",
        as_attachment=False,
        download_name=f"{source.stem}.pdf",
        conditional=True,
        max_age=3600,
    )
    response.headers["Content-Disposition"] = (
        f"inline; filename*=UTF-8''{quote(source.stem + '.pdf')}"
    )
    response.headers["Cache-Control"] = "private, max-age=3600"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def get_picturelist_impl(target_dir_override: str | None = None):
    target_dir = _to_local_host_path(str(target_dir_override or "").strip()) or get_fault_file_path_by_username("user1")
    if not os.path.isabs(target_dir) and not _is_windows_abs_path(target_dir):
        target_dir = os.path.abspath(os.path.join(BASE_DIR, target_dir))

    files_root = os.path.abspath(FILES_DIR)

    def find_and_sort_images_by_time(filepath):
        cache_key = os.path.abspath(str(filepath or ""))
        cached = _PICTURELIST_CACHE.get(cache_key)
        if cached and (time.time() - cached[0]) < _PICTURELIST_TTL:
            return cached[1]

        image_extensions = {".png", ".jpg", ".jpeg", ".gif", ".svg", ".bmp", ".tiff", ".pdf"}
        image_list = []
        if not os.path.exists(filepath):
            return []

        for root, _dirs, files in os.walk(filepath):
            for file in files:
                if os.path.splitext(file)[1].lower() in image_extensions:
                    full_path = os.path.join(root, file)
                    if not full_path.startswith(files_root):
                        continue
                    try:
                        url = with_public_url(full_path)
                        image_list.append({
                            "full_path": full_path,
                            "ctime": os.path.getmtime(full_path),
                            "url": url,
                        })
                    except Exception:
                        continue

        sorted_images = sorted(image_list, key=lambda x: x["ctime"], reverse=True)
        result = []
        for idx, img in enumerate(sorted_images):
            artifact = public_artifact_payload(ensure_artifact_for_path(img["full_path"], working_dir=target_dir_override or target_dir))
            item = {"id": idx, "path": img["url"], "name": os.path.basename(img["full_path"])}
            if artifact:
                item["artifact"] = artifact
                item["imageId"] = artifact.get("imageId")
            result.append(item)
        _PICTURELIST_CACHE[cache_key] = (time.time(), result)
        return result

    picture_list = find_and_sort_images_by_time(target_dir)
    # Do not fallback to scanning the whole /files tree. On projects with many BioLab
    # artifacts this blocks the backend and makes AI Chat look like it spins forever.
    return jsonify(final_data(200, "ok", {"pictureList": picture_list})), 200


def get_last_csv_info_impl(target_dir_override: str | None = None):
    target_dir = _to_local_host_path(str(target_dir_override or "").strip()) or get_fault_file_path_by_username("user1") or FILES_DIR
    if not os.path.isabs(target_dir) and not _is_windows_abs_path(target_dir):
        target_dir = os.path.abspath(os.path.join(BASE_DIR, target_dir))

    cache_key = os.path.abspath(str(target_dir or ""))
    cached = _CSV_RESULT_CACHE.get(cache_key)
    if cached and (time.time() - cached[0]) < _RESULT_SCAN_TTL:
        return jsonify(final_data(200, "ok", cached[1])), 200

    def find_newest_data_file(filepath):
        candidates = []
        if not os.path.exists(filepath):
            return None

        valid_exts = (".csv", ".xlsx", ".xls", ".txt", ".tsv")

        for root, _dirs, files in os.walk(filepath):
            for file in files:
                if file.lower().endswith(valid_exts) and not file.startswith("~$"):
                    candidates.append(os.path.join(root, file))

        if not candidates:
            return None
        candidates.sort(key=lambda x: os.path.getmtime(x), reverse=True)
        return candidates[0]

    try:
        file_path = find_newest_data_file(target_dir)
        if not file_path:
            empty_res = {"dataSource": [], "columns": [], "fileName": ""}
            _CSV_RESULT_CACHE[cache_key] = (time.time(), empty_res)
            return jsonify(final_data(200, "ok", empty_res)), 200

        data = []
        ext = file_path.lower()

        if ext.endswith((".csv", ".txt", ".tsv")):
            encoding = detect_file_encoding(file_path)
            try:
                df = pd.read_csv(file_path, sep=None, engine="python", encoding=encoding)
                df = df.fillna("")
                data = df.head(50).to_dict(orient="records")
            except Exception as e:
                _log_warning("CSV/TXT read error:", e)
                data = []
        else:
            data = process_xlsx(file_path)

        if not data:
            empty_res = {"dataSource": [], "columns": [], "fileName": os.path.basename(file_path)}
            _CSV_RESULT_CACHE[cache_key] = (time.time(), empty_res)
            return (
                jsonify(final_data(200, "ok", empty_res)),
                200,
            )

        columns = list(data[0].keys()) if data else []
        columns_config = [
            {"key": f"col_{i}", "dataIndex": col, "title": col, "width": 150, "ellipsis": True}
            for i, col in enumerate(columns)
        ]
        res = {"dataSource": data, "columns": columns_config, "fileName": os.path.basename(file_path)}
        _CSV_RESULT_CACHE[cache_key] = (time.time(), res)
        return jsonify(final_data(200, "ok", res)), 200
    except Exception as e:
        _log_warning("Error processing data file:", e)
        empty_res = {"dataSource": [], "columns": [], "fileName": ""}
        _CSV_RESULT_CACHE[cache_key] = (time.time(), empty_res)
        return jsonify(final_data(200, f"Error: {str(e)}", empty_res)), 200


def _build_table_preview_result(rows: list[dict] | None) -> dict:
    if not rows:
        return {"dataSource": [], "columns": []}

    data_source = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            continue
        clean_row = {"key": f"row_{idx}"}
        for key, value in row.items():
            name = str(key)
            try:
                if pd.isna(value):
                    value = ""
            except Exception:
                pass
            if isinstance(value, (dict, list)):
                clean_row[name] = json.dumps(value, ensure_ascii=False)
            else:
                clean_row[name] = value
        data_source.append(clean_row)

    if not data_source:
        return {"dataSource": [], "columns": []}

    columns = []
    display_keys = [k for k in data_source[0].keys() if k != "key"]
    for idx, col in enumerate(display_keys):
        columns.append(
            {
                "key": f"col_{idx}",
                "dataIndex": col,
                "title": col,
                "width": 180,
                "ellipsis": True,
            }
        )
    return {"dataSource": data_source, "columns": columns}


def _notebook_text(value) -> str:
    if isinstance(value, list):
        return "".join(str(part) for part in value)
    if value is None:
        return ""
    return str(value)


def _truncate_notebook_text(value, limit: int) -> tuple[str, bool]:
    text = _notebook_text(value)
    if len(text) <= limit:
        return text, False
    return text[:limit] + "\n… [preview truncated]", True


def _build_notebook_output(output: dict, output_index: int) -> dict:
    output_type = str(output.get("output_type") or "unknown")
    result = {
        "index": output_index,
        "outputType": output_type,
        "format": "plain",
        "name": str(output.get("name") or ""),
        "text": "",
        "imageDataUrl": None,
        "errorName": None,
        "errorValue": None,
        "truncated": False,
        "safeMode": True,
    }

    if output_type == "stream":
        result["text"], result["truncated"] = _truncate_notebook_text(
            output.get("text"), _NOTEBOOK_MAX_OUTPUT_CHARS
        )
        return result

    if output_type == "error":
        traceback_text, truncated = _truncate_notebook_text(
            output.get("traceback"), _NOTEBOOK_MAX_OUTPUT_CHARS
        )
        result.update(
            {
                "format": "error",
                "errorName": str(output.get("ename") or "Error"),
                "errorValue": str(output.get("evalue") or ""),
                "text": traceback_text,
                "truncated": truncated,
            }
        )
        return result

    data = output.get("data")
    if not isinstance(data, dict):
        result["text"] = "This output has no supported display data."
        return result

    for mime_type, image_type in (("image/png", "png"), ("image/jpeg", "jpeg")):
        image_base64 = _notebook_text(data.get(mime_type)).strip()
        if image_base64:
            if len(image_base64) <= _NOTEBOOK_MAX_IMAGE_BASE64_CHARS:
                result["format"] = "image"
                result["imageDataUrl"] = f"data:image/{image_type};base64,{image_base64}"
            else:
                result["format"] = "image-omitted"
                result["text"] = "Image output is too large for inline preview. Download the notebook to inspect it."
                result["truncated"] = True
            return result

    if data.get("text/markdown") is not None:
        result["format"] = "markdown"
        result["text"], result["truncated"] = _truncate_notebook_text(
            data.get("text/markdown"), _NOTEBOOK_MAX_OUTPUT_CHARS
        )
    elif data.get("text/plain") is not None:
        result["text"], result["truncated"] = _truncate_notebook_text(
            data.get("text/plain"), _NOTEBOOK_MAX_OUTPUT_CHARS
        )
    elif data.get("application/json") is not None:
        result["format"] = "json"
        try:
            json_text = json.dumps(data.get("application/json"), indent=2, ensure_ascii=False)
        except (TypeError, ValueError):
            json_text = _notebook_text(data.get("application/json"))
        result["text"], result["truncated"] = _truncate_notebook_text(
            json_text, _NOTEBOOK_MAX_OUTPUT_CHARS
        )
    elif data.get("text/html") is not None:
        result["format"] = "html-source"
        result["text"], result["truncated"] = _truncate_notebook_text(
            data.get("text/html"), _NOTEBOOK_MAX_OUTPUT_CHARS
        )
    elif data.get("application/javascript") is not None:
        result["format"] = "javascript-source"
        result["text"], result["truncated"] = _truncate_notebook_text(
            data.get("application/javascript"), _NOTEBOOK_MAX_OUTPUT_CHARS
        )
    else:
        result["text"] = "Interactive or unsupported output was omitted from the safe preview."
    return result


def _build_notebook_preview_result(file_path: str) -> dict:
    result = {
        "nbformat": None,
        "nbformatMinor": None,
        "kernelName": "",
        "language": "",
        "cells": [],
        "cellCount": 0,
        "truncatedCells": False,
        "safeMode": True,
        "error": None,
    }
    try:
        file_size = os.path.getsize(file_path)
        if file_size > _NOTEBOOK_MAX_BYTES:
            result["error"] = (
                f"Notebook is {file_size / (1024 * 1024):.1f} MiB; "
                f"safe inline preview is limited to {_NOTEBOOK_MAX_BYTES // (1024 * 1024)} MiB."
            )
            return result

        with open(file_path, "r", encoding="utf-8-sig") as notebook_file:
            notebook = json.load(notebook_file)
        if not isinstance(notebook, dict):
            raise ValueError("Notebook root must be a JSON object.")

        metadata = notebook.get("metadata") if isinstance(notebook.get("metadata"), dict) else {}
        kernelspec = metadata.get("kernelspec") if isinstance(metadata.get("kernelspec"), dict) else {}
        language_info = metadata.get("language_info") if isinstance(metadata.get("language_info"), dict) else {}
        cells = notebook.get("cells") if isinstance(notebook.get("cells"), list) else []
        result.update(
            {
                "nbformat": notebook.get("nbformat"),
                "nbformatMinor": notebook.get("nbformat_minor"),
                "kernelName": str(kernelspec.get("display_name") or kernelspec.get("name") or ""),
                "language": str(language_info.get("name") or ""),
                "cellCount": len(cells),
                "truncatedCells": len(cells) > _NOTEBOOK_MAX_CELLS,
            }
        )

        for cell_index, cell in enumerate(cells[:_NOTEBOOK_MAX_CELLS]):
            if not isinstance(cell, dict):
                continue
            cell_type = str(cell.get("cell_type") or "raw")
            if cell_type not in {"code", "markdown", "raw"}:
                cell_type = "raw"
            source, source_truncated = _truncate_notebook_text(
                cell.get("source"), _NOTEBOOK_MAX_SOURCE_CHARS
            )
            outputs = cell.get("outputs") if isinstance(cell.get("outputs"), list) else []
            result["cells"].append(
                {
                    "index": cell_index,
                    "cellType": cell_type,
                    "executionCount": cell.get("execution_count"),
                    "source": source,
                    "sourceTruncated": source_truncated,
                    "outputs": [
                        _build_notebook_output(output, output_index)
                        for output_index, output in enumerate(outputs)
                        if isinstance(output, dict)
                    ],
                }
            )
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        result["error"] = f"Failed to parse notebook: {exc}"
    return result


def get_file_preview_impl(path: str | None):
    if not path:
        return jsonify(final_data(400, "Path required", None)), 400

    check_path = _to_local_host_path(path)
    if not os.path.exists(check_path):
        if check_path.startswith("/mnt/"):
            match = re.match(r"/mnt/([a-zA-Z])/(.*)", check_path)
            if match:
                drive, rest = match.groups()
                rest_win = rest.replace("/", "\\")
                check_path = f"{drive.upper()}:\\{rest_win}"
        elif _is_windows_abs_path(check_path):
            check_path = _windows_to_wsl_path(check_path)
        else:
            check_path = _to_local_host_path(check_path)

    data_notes = ""
    data_content = None

    try:
        bundle = get_file_bundle_by_path(check_path)
        file_record = bundle.get("file")
        if not file_record and path and path != check_path:
            bundle = get_file_bundle_by_path(path)
            file_record = bundle.get("file")

        if file_record:
            bundle = get_file_bundle_by_path(check_path)
            notes_record = bundle.get("file_notes")
            if notes_record and notes_record.get("payload_char"):
                data_notes = str(notes_record.get("payload_char") or "")

            data_record = bundle.get("data_text")
            if data_record and data_record.get("payload_json") is not None:
                data_content = data_record.get("payload_json")
    except Exception as e:
        _log_warning("Preview error:", e)

    download_url = with_public_url(check_path)
    res_data = {
        "type": "unknown",
        "csvResult": {"dataSource": [], "columns": []},
        "txtResult": None,
        "imgResult": None,
        "metaText": data_notes,
        "dataNotes": data_notes,
        "downloadUrl": download_url,
        "previewUrl": None,
        "previewError": None,
        "metaSource": None,
        "importPackId": None,
        "sourceSha256": None,
        "sharePackInfo": None,
    }

    if isinstance(data_content, dict):
        res_data["metaSource"] = data_content.get("meta_source")
        res_data["importPackId"] = data_content.get("import_pack_id")
        res_data["sourceSha256"] = data_content.get("source_sha256")
        if data_content.get("meta_source") == "imported_biopack":
            import_manifest = data_content.get("import_manifest") if isinstance(data_content.get("import_manifest"), dict) else {}
            exported_from = data_content.get("exported_from") if isinstance(data_content.get("exported_from"), dict) else {}
            res_data["sharePackInfo"] = {
                "packId": data_content.get("import_pack_id"),
                "sourceSha256": data_content.get("source_sha256"),
                "sourceApp": import_manifest.get("source_app"),
                "packCreatedAt": import_manifest.get("created_at"),
                "originalFilename": import_manifest.get("original_filename"),
                "mimeType": import_manifest.get("mime_type"),
                "payloadSizeBytes": import_manifest.get("payload_size_bytes"),
                "exportedProjectName": exported_from.get("project_name"),
                "exportedOriginalPath": exported_from.get("original_path"),
            }

    lower_path = str(check_path).lower()
    if lower_path.endswith((".png", ".jpg", ".jpeg", ".gif", ".svg", ".bmp", ".webp")):
        res_data["type"] = "image"
        res_data["imgResult"] = download_url
        res_data["metaText"] = None
        artifact = public_artifact_payload(
            ensure_artifact_for_path(
                check_path,
                working_dir=os.path.dirname(check_path) if os.path.isfile(check_path) else check_path,
                chat_id="file_manager",
            )
        )
        if artifact:
            res_data["imageArtifact"] = artifact
            res_data["figNotes"] = artifact.get("figNotes") or {}
            res_data["figNotesMarkdown"] = artifact.get("figNotesMarkdown") or ""
    elif lower_path.endswith(".pdf"):
        res_data["type"] = "pdf"
        res_data["downloadUrl"] = download_url
        res_data["metaText"] = None
    elif lower_path.endswith(".docx"):
        res_data["type"] = "docx"
        res_data["downloadUrl"] = download_url
        try:
            _ensure_docx_pdf_preview(check_path)
            res_data["previewUrl"] = (
                "/api/files/docx-preview?path=" + quote(check_path, safe="")
            )
        except Exception as exc:
            _log_warning("DOCX preview render error:", exc)
            res_data["previewError"] = str(exc)
            res_data["txtResult"] = f"Word preview unavailable: {exc}"
    elif lower_path.endswith(".ipynb") and os.path.isfile(check_path):
        res_data["type"] = "notebook"
        res_data["notebookResult"] = _build_notebook_preview_result(check_path)
    elif lower_path.endswith((".csv", ".tsv")) and os.path.isfile(check_path):
        try:
            encoding = detect_file_encoding(check_path)
            sep = "\t" if lower_path.endswith(".tsv") else None
            if sep is not None:
                df = pd.read_csv(check_path, sep=sep, encoding=encoding)
            else:
                df = pd.read_csv(check_path, sep=None, engine="python", encoding=encoding)
            df = df.fillna("")
            rows = df.head(200).to_dict(orient="records")
            res_data["type"] = "csv"
            res_data["csvResult"] = _build_table_preview_result(rows)
            if not rows:
                res_data["txtResult"] = "CSV/TSV file is empty."
        except Exception as e:
            _log_warning("CSV/TSV preview parse error:", e)
            res_data["type"] = "txt"
            res_data["txtResult"] = f"Failed to parse CSV/TSV preview: {e}"
    elif lower_path.endswith((".xlsx", ".xls")) and os.path.isfile(check_path):
        try:
            rows = process_xlsx(check_path)
            res_data["type"] = "xlsx"
            res_data["csvResult"] = _build_table_preview_result(rows if isinstance(rows, list) else [])
            if not rows:
                res_data["txtResult"] = "Excel file has no rows in the first sheet."
        except Exception as e:
            _log_warning("XLSX preview parse error:", e)
            res_data["type"] = "txt"
            res_data["txtResult"] = f"Failed to parse Excel preview: {e}"
    elif data_content:
        if isinstance(data_content, str):
            res_data["type"] = "txt"
            res_data["txtResult"] = data_content
        else:
            res_data["type"] = "txt"
            res_data["txtResult"] = json.dumps(data_content, indent=2, ensure_ascii=False)
    elif os.path.isfile(check_path):
        text_like_ext = (
            ".txt",
            ".md",
            ".html",
            ".htm",
            ".json",
            ".log",
            ".py",
            ".r",
            ".sh",
            ".yml",
            ".yaml",
            ".toml",
            ".ini",
            ".cfg",
        )
        if lower_path.endswith((".html", ".htm")):
            res_data["type"] = "html"
            res_data["txtResult"] = None
        elif lower_path.endswith(text_like_ext):
            try:
                encoding = detect_file_encoding(check_path)
                with open(check_path, "r", encoding=encoding, errors="ignore") as f:
                    res_data["txtResult"] = f.read(300_000)
                res_data["type"] = "txt"
            except Exception as e:
                _log_warning("Text preview read error:", e)
                res_data["type"] = "txt"
                res_data["txtResult"] = f"Failed to read file: {e}"
        else:
            res_data["type"] = "txt"
            res_data["txtResult"] = "Preview is not available for this file type. Please download the file."
    else:
        res_data["type"] = "txt"
        res_data["txtResult"] = "Data is not available in the file index yet."

    return jsonify(final_data(200, "ok", res_data)), 200
