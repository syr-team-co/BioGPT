from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import shutil
import stat
import tempfile
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.files.file_meta_registry_service import (
    get_file_record_by_id,
    get_file_record_by_path,
    get_latest_data_text,
    get_latest_file_notes,
    load_project_file_index,
    resolve_project_path,
    save_data_text,
    save_meta_text,
    upsert_file_record,
)


BIOPACK_FORMAT = "biopack"
BIOPACK_VERSION = 1
MAX_BIOPACK_BYTES = 2 * 1024 * 1024 * 1024
VALID_CONFLICT_MODES = {"rename", "fail", "overwrite"}

BASE_DIR = str(Path(__file__).resolve().parents[3])
FILES_DIR = os.path.abspath(os.path.join(BASE_DIR, "files"))


class SharePackError(Exception):
    pass


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _safe_filename(value: str) -> str:
    text = os.path.basename(str(value or "").strip()).strip()
    text = text.replace("\\", "_").replace("/", "_")
    return text or "payload.bin"


def _pack_download_name(original_filename: str) -> str:
    base_name = os.path.splitext(_safe_filename(original_filename))[0] or "share_pack"
    return f"{base_name}.biopack"


def _normalize_member_name(name: str) -> str:
    return str(name or "").replace("\\", "/").strip("/")


def _ensure_safe_member_name(name: str) -> str:
    normalized = _normalize_member_name(name)
    if not normalized:
        raise SharePackError("invalid zip entry")
    parts = normalized.split("/")
    if any(part in {"", ".", ".."} for part in parts):
        raise SharePackError(f"unsafe zip entry: {name}")
    if normalized.startswith("/"):
        raise SharePackError(f"unsafe absolute zip entry: {name}")
    return normalized


def _is_zip_symlink(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    return stat.S_ISLNK(mode)


def _resolve_export_file(*, project_path: str, file_id: int | None = None, path: str | None = None) -> tuple[dict[str, Any], str]:
    safe_project = resolve_project_path(path or project_path, project_path=project_path)
    if int(file_id or 0) > 0:
        row = get_file_record_by_id(project_path=safe_project, file_id=int(file_id or 0))
        if row is None:
            raise SharePackError("file_id not found in project index")
        return row, safe_project
    file_record, resolved_project = get_file_record_by_path(path or "", project_path=safe_project)
    # FileManager often uses the global files root as workDir while the selected file
    # lives under a nested project folder. In that case, retry without forcing the
    # explicit project path so the registry can derive the real project bundle.
    if file_record is None and path:
        file_record, resolved_project = get_file_record_by_path(path or "", project_path=None)
    if file_record is None:
        raise SharePackError("file path not found in project index")
    return file_record, resolved_project


def _build_metadata_json(*, file_record: dict[str, Any], data_text: dict[str, Any] | None, project_path: str) -> dict[str, Any]:
    payload_json = dict((data_text or {}).get("payload_json") or {})
    payload_copy = json.loads(json.dumps(payload_json, ensure_ascii=False)) if payload_json else {}
    meta_block = payload_copy.get("meta") if isinstance(payload_copy.get("meta"), dict) else {}
    return {
        "object_id": "file_1",
        "file_type": (payload_copy.get("file_type") or file_record.get("extension") or "").lstrip(".").upper() or "FILE",
        "parser": payload_copy.get("parser") or meta_block.get("parser") or payload_copy.get("meta.parser") or "unknown",
        "encoding": (data_text or {}).get("probable_encoding") or payload_copy.get("encoding") or "unknown",
        "size_bytes": int(file_record.get("size_bytes") or 0),
        "sha256": file_record.get("sha256"),
        "structured_metadata": payload_copy.get("structured_metadata") or {
            key: value
            for key, value in payload_copy.items()
            if key not in {"summary", "quality_notes", "modality_guess", "file_name", "file_type", "parser", "size_bytes"}
        },
        "ai_summary": {
            "summary": payload_copy.get("summary") or "",
            "modality_guess": payload_copy.get("modality_guess"),
            "quality_notes": payload_copy.get("quality_notes"),
        },
        "exported_from": {
            "project_name": os.path.basename(str(project_path or "").rstrip("/\\")),
            "original_path": file_record.get("storage_path"),
        },
    }


def export_share_pack(*, project_path: str, file_id: int | None = None, path: str | None = None) -> dict[str, Any]:
    file_record, resolved_project = _resolve_export_file(project_path=project_path, file_id=file_id, path=path)
    storage_path = str(file_record.get("storage_path") or "").strip()
    if not storage_path or not os.path.isfile(storage_path):
        raise SharePackError("source file does not exist on disk")

    latest_notes = get_latest_file_notes(project_path=resolved_project, file_id=int(file_record.get("id") or 0))

    latest_data = get_latest_data_text(project_path=resolved_project, file_id=int(file_record.get("id") or 0))
    actual_sha256 = _sha256_file(storage_path)
    original_filename = _safe_filename(file_record.get("file_name") or os.path.basename(storage_path))
    mimetype = file_record.get("mime_type") or mimetypes.guess_type(original_filename)[0] or "application/octet-stream"
    metadata_json = _build_metadata_json(file_record=file_record, data_text=latest_data, project_path=resolved_project)

    manifest = {
        "format": BIOPACK_FORMAT,
        "version": BIOPACK_VERSION,
        "pack_id": f"pack_{uuid.uuid4().hex}",
        "created_at": _now_iso(),
        "source": {
            "app": "syrBioGPT",
            "export_type": "single_file",
        },
        "payload": {
            "object_id": "file_1",
            "original_filename": original_filename,
            "stored_path": f"data/{original_filename}",
            "mime_type": mimetype,
            "size_bytes": int(file_record.get("size_bytes") or os.path.getsize(storage_path)),
            "sha256": actual_sha256,
        },
        "meta": {
            "notes_path": "meta/notes.md",
            "metadata_path": "meta/metadata.json",
        },
    }

    temp_dir = tempfile.mkdtemp(prefix="biopack_export_")
    pack_path = os.path.join(temp_dir, _pack_download_name(original_filename))
    with zipfile.ZipFile(pack_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        zf.writestr("meta/notes.md", str((latest_notes or {}).get("payload_char") or ""))
        zf.writestr("meta/metadata.json", json.dumps(metadata_json, ensure_ascii=False, indent=2))
        zf.write(storage_path, arcname=f"data/{original_filename}")

    return {
        "pack_path": pack_path,
        "download_name": _pack_download_name(original_filename),
        "cleanup_dir": temp_dir,
        "manifest": manifest,
    }


def _load_share_pack(zip_obj: zipfile.ZipFile) -> tuple[dict[str, Any], zipfile.ZipInfo, str, dict[str, Any], str]:
    infos = zip_obj.infolist()
    if not infos:
        raise SharePackError("empty share pack")
    if sum(max(0, int(info.file_size or 0)) for info in infos) > MAX_BIOPACK_BYTES:
        raise SharePackError("share pack exceeds size limit")

    info_map: dict[str, zipfile.ZipInfo] = {}
    for info in infos:
        if info.is_dir():
            continue
        if _is_zip_symlink(info):
            raise SharePackError("share pack contains symlink entries")
        safe_name = _ensure_safe_member_name(info.filename)
        info_map[safe_name] = info

    manifest_info = info_map.get("manifest.json")
    if manifest_info is None:
        raise SharePackError("manifest.json is required")
    manifest = json.loads(zip_obj.read(manifest_info).decode("utf-8"))
    if manifest.get("format") != BIOPACK_FORMAT:
        raise SharePackError("unsupported share pack format")
    if int(manifest.get("version") or 0) != BIOPACK_VERSION:
        raise SharePackError("unsupported share pack version")

    payload = manifest.get("payload") if isinstance(manifest.get("payload"), dict) else {}
    meta = manifest.get("meta") if isinstance(manifest.get("meta"), dict) else {}
    payload_path = _ensure_safe_member_name(str(payload.get("stored_path") or ""))
    notes_path = _ensure_safe_member_name(str(meta.get("notes_path") or meta.get("metatext_path") or ""))
    metadata_path = _ensure_safe_member_name(str(meta.get("metadata_path") or ""))
    payload_info = info_map.get(payload_path)
    if payload_info is None:
        raise SharePackError("payload file missing from share pack")
    if notes_path and notes_path not in info_map:
        raise SharePackError("notes file missing from share pack")
    if metadata_path not in info_map:
        raise SharePackError("meta/metadata.json missing from share pack")

    metadata_json = json.loads(zip_obj.read(info_map[metadata_path]).decode("utf-8"))
    notes_text = zip_obj.read(info_map[notes_path]).decode("utf-8") if notes_path else ""

    return manifest, payload_info, notes_text, metadata_json, payload_path


def _find_duplicate_by_sha256(project_path: str, sha256_value: str) -> dict[str, Any] | None:
    index = load_project_file_index(project_path)
    for item in index.get("files") or []:
        if not isinstance(item, dict):
            continue
        if bool(item.get("is_directory")):
            continue
        if str(item.get("sha256") or "").strip() != str(sha256_value or "").strip():
            continue
        storage_path = str(item.get("storage_path") or "").strip()
        if storage_path and os.path.exists(storage_path):
            return item
    return None


def inspect_share_pack(uploaded_file) -> dict[str, Any]:
    try:
        try:
            uploaded_file.stream.seek(0)
        except Exception:
            pass
        with zipfile.ZipFile(uploaded_file.stream) as zf:
            manifest, payload_info, notes_text, metadata_json, _payload_path = _load_share_pack(zf)
            expected_sha = str(((manifest.get("payload") or {}).get("sha256") or "")).strip()
            digest = hashlib.sha256()
            with zf.open(payload_info, "r") as src:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            actual_sha = digest.hexdigest()
            preview_text = str(notes_text or "").strip()
            preview_excerpt = preview_text[:800]
            metadata_copy = dict(metadata_json or {})
            return {
                "format": manifest.get("format"),
                "version": manifest.get("version"),
                "pack_id": manifest.get("pack_id"),
                "created_at": manifest.get("created_at"),
                "source": manifest.get("source") if isinstance(manifest.get("source"), dict) else {},
                "payload": {
                    "original_filename": ((manifest.get("payload") or {}).get("original_filename")),
                    "mime_type": ((manifest.get("payload") or {}).get("mime_type")),
                    "size_bytes": int(((manifest.get("payload") or {}).get("size_bytes") or 0)),
                    "expected_sha256": expected_sha or None,
                    "actual_sha256": actual_sha,
                    "sha256_verified": (not expected_sha) or expected_sha == actual_sha,
                },
                "metadata": metadata_copy,
                "notes_excerpt": preview_excerpt,
                "notes_length": len(preview_text),
            }
    except zipfile.BadZipFile as exc:
        raise SharePackError(f"invalid share pack: {exc}") from exc


def _build_unique_import_path(project_path: str, original_filename: str) -> str:
    imports_dir = os.path.join(project_path, "imports")
    os.makedirs(imports_dir, exist_ok=True)
    safe_name = _safe_filename(original_filename)
    stem, ext = os.path.splitext(safe_name)
    candidate = os.path.join(imports_dir, safe_name)
    counter = 1
    while os.path.exists(candidate):
        candidate = os.path.join(imports_dir, f"{stem}_{counter}{ext}")
        counter += 1
    return candidate


def _resolve_import_target_path(project_path: str, original_filename: str, *, conflict_mode: str) -> str:
    imports_dir = os.path.join(project_path, "imports")
    os.makedirs(imports_dir, exist_ok=True)
    safe_name = _safe_filename(original_filename)
    candidate = os.path.join(imports_dir, safe_name)
    mode = str(conflict_mode or "rename").strip().lower()
    if mode not in VALID_CONFLICT_MODES:
        raise SharePackError(f"unsupported conflict mode: {conflict_mode}")
    if mode == "rename":
        return _build_unique_import_path(project_path, original_filename)
    if mode == "fail":
        if os.path.exists(candidate):
            raise SharePackError(f"import target already exists: {candidate}")
        return candidate
    return candidate


def import_share_pack(uploaded_file, *, project_path: str, conflict_mode: str = "rename") -> dict[str, Any]:
    target_project = resolve_project_path(project_path, project_path=project_path)
    if not target_project:
        raise SharePackError("project_path is required")
    os.makedirs(target_project, exist_ok=True)
    safe_conflict_mode = str(conflict_mode or "rename").strip().lower()
    if safe_conflict_mode not in VALID_CONFLICT_MODES:
        raise SharePackError(f"unsupported conflict mode: {conflict_mode}")

    temp_dir = tempfile.mkdtemp(prefix="biopack_import_")
    temp_payload_path = os.path.join(temp_dir, "payload.tmp")
    try:
        try:
            uploaded_file.stream.seek(0)
        except Exception:
            pass
        with zipfile.ZipFile(uploaded_file.stream) as zf:
            manifest, payload_info, notes_text, metadata_json, _payload_path = _load_share_pack(zf)
            expected_sha = str(((manifest.get("payload") or {}).get("sha256") or "")).strip()
            original_filename = str(((manifest.get("payload") or {}).get("original_filename") or "payload.bin")).strip()
            mime_type = str(((manifest.get("payload") or {}).get("mime_type") or "")).strip() or None

            digest = hashlib.sha256()
            with zf.open(payload_info, "r") as src, open(temp_payload_path, "wb") as dst:
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
                    digest.update(chunk)
            actual_sha = digest.hexdigest()
            if expected_sha and actual_sha != expected_sha:
                raise SharePackError("share pack payload sha256 mismatch")

            duplicate_file = _find_duplicate_by_sha256(target_project, actual_sha)
            imported_path = None
            if duplicate_file is not None:
                imported_path = str(duplicate_file.get("storage_path") or "").strip()
                file_record = duplicate_file
                duplicate = True
                overwritten = False
            else:
                imported_path = _resolve_import_target_path(target_project, original_filename, conflict_mode=safe_conflict_mode)
                os.makedirs(os.path.dirname(imported_path), exist_ok=True)
                overwritten = bool(os.path.exists(imported_path))
                shutil.move(temp_payload_path, imported_path)
                file_record = upsert_file_record(imported_path, project_path=target_project, sha256=actual_sha, mime_type=mime_type)
                duplicate = False

            if file_record is None:
                raise SharePackError("failed to register imported payload")

            metadata_payload = dict(metadata_json or {})
            metadata_payload["meta_source"] = "imported_biopack"
            metadata_payload["import_pack_id"] = manifest.get("pack_id")
            metadata_payload["source_sha256"] = actual_sha
            metadata_payload["import_manifest"] = {
                "pack_id": manifest.get("pack_id"),
                "created_at": manifest.get("created_at"),
                "source_app": ((manifest.get("source") or {}).get("app") if isinstance(manifest.get("source"), dict) else None),
                "original_filename": original_filename,
                "mime_type": mime_type,
                "payload_size_bytes": int(((manifest.get("payload") or {}).get("size_bytes") or 0)),
            }
            data_row = save_data_text(
                project_path=target_project,
                file_id=int(file_record.get("id") or 0),
                sha256=actual_sha,
                version="imported_biopack",
                opener_strategy=str(metadata_payload.get("parser") or "imported_biopack"),
                probable_encoding=str(metadata_payload.get("encoding") or "unknown"),
                is_binary=not str(mime_type or "").startswith("text/"),
                payload_json=metadata_payload,
            )
            notes_row = save_meta_text(
                project_path=target_project,
                file_id=int(file_record.get("id") or 0),
                data_text_id=int(data_row.get("id") or 0),
                version="imported_biopack",
                datatype="notes",
                confidence=1.0,
                payload_char=notes_text,
            )
            return {
                "path": imported_path,
                "file_id": int(file_record.get("id") or 0),
                "notes_id": int(notes_row.get("id") or 0),
                "data_text_id": int(data_row.get("id") or 0),
                "notes_imported": bool(str(notes_text or "").strip()),
                "sha256_verified": True,
                "duplicate_reused": duplicate,
                "conflict_mode": safe_conflict_mode,
                "overwritten": overwritten,
                "import_pack_id": manifest.get("pack_id"),
            }
    except zipfile.BadZipFile as exc:
        raise SharePackError(f"invalid share pack: {exc}") from exc
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)
