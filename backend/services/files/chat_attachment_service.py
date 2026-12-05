from __future__ import annotations

import base64
import hashlib
import mimetypes
import re
import unicodedata
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from backend.services.biolab.worker.container_runtime_service import resolve_project_data_dir
from backend.services.biolab.worker.worker_registry_service import (
    _resolve_worker_workspace_path,
    get_worker_record,
)

MAX_ATTACHMENT_BYTES = 25 * 1024 * 1024
MAX_IMAGE_MODEL_BYTES = 12 * 1024 * 1024
MAX_ATTACHMENT_TEXT_CHARS = 24_000
MAX_TOTAL_ATTACHMENT_TEXT_CHARS = 60_000

_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
_DOCUMENT_EXTENSIONS = {".pdf", ".docx"}
_TABLE_EXTENSIONS = {".csv", ".tsv", ".xlsx"}
_TEXT_EXTENSIONS = {
    ".txt", ".md", ".json", ".yaml", ".yml",
    ".py", ".r", ".js", ".ts", ".sh", ".ps1", ".ipynb",
}
_ALLOWED_EXTENSIONS = (
    _IMAGE_EXTENSIONS | _DOCUMENT_EXTENSIONS | _TABLE_EXTENSIONS | _TEXT_EXTENSIONS
)


def _safe_filename(value: Any) -> str:
    raw = unicodedata.normalize("NFKC", str(value or "").strip())
    raw = raw.replace("\\", "_").replace("/", "_").replace("\x00", "")
    raw = re.sub(r"[\x00-\x1f\x7f]+", "", raw)
    raw = re.sub(r"\s+", "_", raw)
    raw = re.sub(r"[^\w.()\-\u4e00-\u9fff]+", "_", raw, flags=re.UNICODE)
    raw = raw.strip("._")[:140]
    return raw or "attachment"


def _kind_for_extension(extension: str) -> str:
    if extension in _IMAGE_EXTENSIONS:
        return "image"
    if extension in _DOCUMENT_EXTENSIONS:
        return "document"
    if extension in _TABLE_EXTENSIONS:
        return "table"
    return "text"


def _category_for_kind(kind: str) -> str:
    return {
        "image": "images",
        "document": "documents",
        "table": "tables",
        "text": "documents",
    }.get(kind, "documents")


def _validate_payload(filename: str, raw: bytes) -> tuple[str, str, str]:
    safe_name = _safe_filename(filename)
    extension = Path(safe_name).suffix.lower()
    if extension not in _ALLOWED_EXTENSIONS:
        supported = ", ".join(sorted(_ALLOWED_EXTENSIONS))
        raise ValueError(f"Unsupported attachment type. Supported: {supported}")
    if not raw:
        raise ValueError("Attachment is empty")
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise ValueError(f"Attachment is larger than {MAX_ATTACHMENT_BYTES // (1024 * 1024)} MB")

    signatures_ok = True
    if extension == ".pdf":
        signatures_ok = raw.startswith(b"%PDF-")
    elif extension == ".png":
        signatures_ok = raw.startswith(b"\x89PNG\r\n\x1a\n")
    elif extension in {".jpg", ".jpeg"}:
        signatures_ok = raw.startswith(b"\xff\xd8\xff")
    elif extension == ".gif":
        signatures_ok = raw.startswith((b"GIF87a", b"GIF89a"))
    elif extension == ".webp":
        signatures_ok = raw.startswith(b"RIFF") and raw[8:12] == b"WEBP"
    elif extension in {".docx", ".xlsx"}:
        signatures_ok = raw.startswith(b"PK")
    if not signatures_ok:
        raise ValueError(f"Attachment contents do not match the {extension} filename")

    mime_type = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
    return safe_name, extension, mime_type


def _unique_target(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem = Path(filename).stem
    suffix = Path(filename).suffix
    for index in range(2, 10_000):
        candidate = directory / f"{stem}_{index}{suffix}"
        if not candidate.exists():
            return candidate
    raise FileExistsError("Could not allocate a unique attachment filename")


def _descriptor(*, target: Path, root: Path, scope: str, mount_root: str, raw: bytes, mime_type: str) -> dict[str, Any]:
    relative_path = target.relative_to(root).as_posix()
    kind = _kind_for_extension(target.suffix.lower())
    digest = hashlib.sha256(raw).hexdigest()
    return {
        "attachment_id": f"att_{digest[:20]}",
        "scope": scope,
        "name": target.name,
        "original_name": target.name,
        "path": relative_path,
        "mounted_path": f"{mount_root.rstrip('/')}/{relative_path}",
        "kind": kind,
        "mime_type": mime_type,
        "size_bytes": len(raw),
        "sha256": digest,
    }


def save_project_attachment(*, project_path: str, file_storage: Any) -> dict[str, Any]:
    filename = str(getattr(file_storage, "filename", "") or "")
    raw = file_storage.stream.read(MAX_ATTACHMENT_BYTES + 1)
    safe_name, extension, mime_type = _validate_payload(filename, raw)
    _project_root, data_dir = resolve_project_data_dir(str(project_path or ""))
    data_root = Path(data_dir).expanduser().resolve()
    if not data_root.is_dir():
        raise FileNotFoundError("Project data directory not found")
    kind = _kind_for_extension(extension)
    directory = data_root / "media" / _category_for_kind(kind)
    directory.mkdir(parents=True, exist_ok=True)
    target = _unique_target(directory, safe_name)
    target.write_bytes(raw)
    return _descriptor(
        target=target,
        root=data_root,
        scope="project",
        mount_root="/workspace/project_data",
        raw=raw,
        mime_type=mime_type,
    )


def save_worker_attachment(*, worker_db_id: int, file_storage: Any) -> dict[str, Any]:
    if get_worker_record(int(worker_db_id or 0)) is None:
        raise FileNotFoundError("Specialist not found")
    filename = str(getattr(file_storage, "filename", "") or "")
    raw = file_storage.stream.read(MAX_ATTACHMENT_BYTES + 1)
    safe_name, extension, mime_type = _validate_payload(filename, raw)
    root, _media, _normalized = _resolve_worker_workspace_path(worker_db_id, "media")
    kind = _kind_for_extension(extension)
    directory = root / "media" / _category_for_kind(kind)
    directory.mkdir(parents=True, exist_ok=True)
    target = _unique_target(directory, safe_name)
    target.write_bytes(raw)
    return _descriptor(
        target=target,
        root=root,
        scope="specialist",
        mount_root="/workspace",
        raw=raw,
        mime_type=mime_type,
    )


def _resolve_project_attachment(project_path: str, relative_path: str) -> tuple[Path, Path]:
    _project_root, data_dir = resolve_project_data_dir(str(project_path or ""))
    root = Path(data_dir).expanduser().resolve()
    target = (root / str(relative_path or "").replace("\\", "/")).resolve()
    try:
        normalized = target.relative_to(root).as_posix()
    except ValueError as exc:
        raise ValueError("Attachment path escapes the Project data directory") from exc
    if not normalized.startswith("media/") or target.is_symlink():
        raise ValueError("Attachment must be stored under project_data/media")
    return root, target


def _resolve_worker_attachment(worker_db_id: int, relative_path: str) -> tuple[Path, Path]:
    root, target, normalized = _resolve_worker_workspace_path(worker_db_id, relative_path)
    if not normalized.startswith("media/") or target.is_symlink():
        raise ValueError("Attachment must be stored under /workspace/media")
    return root, target


def resolve_project_attachment_file(*, project_path: str, relative_path: str) -> Path:
    _root, target = _resolve_project_attachment(project_path, relative_path)
    if not target.is_file():
        raise FileNotFoundError("Project attachment not found")
    return target


def resolve_worker_attachment_file(*, worker_db_id: int, relative_path: str) -> Path:
    _root, target = _resolve_worker_attachment(worker_db_id, relative_path)
    if not target.is_file():
        raise FileNotFoundError("Specialist attachment not found")
    return target


def _canonical_descriptor(*, target: Path, root: Path, scope: str, mount_root: str) -> dict[str, Any]:
    raw = target.read_bytes()
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise ValueError("Attachment is too large")
    _safe_name, _extension, mime_type = _validate_payload(target.name, raw)
    return _descriptor(
        target=target,
        root=root,
        scope=scope,
        mount_root=mount_root,
        raw=raw,
        mime_type=mime_type,
    )


def normalize_project_attachments(*, project_path: str, attachments: Any) -> list[dict[str, Any]]:
    rows = attachments if isinstance(attachments, list) else []
    normalized: list[dict[str, Any]] = []
    for row in rows[:8]:
        if not isinstance(row, dict):
            continue
        root, target = _resolve_project_attachment(project_path, str(row.get("path") or ""))
        if not target.is_file():
            raise FileNotFoundError(f"Project attachment not found: {row.get('path')}")
        normalized.append(_canonical_descriptor(
            target=target,
            root=root,
            scope="project",
            mount_root="/workspace/project_data",
        ))
    return normalized


def normalize_worker_attachments(*, worker_db_id: int, attachments: Any) -> list[dict[str, Any]]:
    rows = attachments if isinstance(attachments, list) else []
    normalized: list[dict[str, Any]] = []
    for row in rows[:8]:
        if not isinstance(row, dict):
            continue
        root, target = _resolve_worker_attachment(worker_db_id, str(row.get("path") or ""))
        if not target.is_file():
            raise FileNotFoundError(f"Specialist attachment not found: {row.get('path')}")
        normalized.append(_canonical_descriptor(
            target=target,
            root=root,
            scope="specialist",
            mount_root="/workspace",
        ))
    return normalized


def _extract_docx_text(path: Path) -> str:
    with zipfile.ZipFile(path) as archive:
        document = archive.read("word/document.xml")
    root = ElementTree.fromstring(document)
    namespace = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    paragraphs: list[str] = []
    for paragraph in root.iter(f"{namespace}p"):
        text = "".join(node.text or "" for node in paragraph.iter(f"{namespace}t")).strip()
        if text:
            paragraphs.append(text)
    return "\n".join(paragraphs)


def _extract_pdf_text(path: Path) -> str:
    errors: list[str] = []
    try:
        from pypdf import PdfReader  # type: ignore

        reader = PdfReader(str(path))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages[:80]).strip()
    except Exception as exc:  # pragma: no cover - dependency availability differs by deployment
        errors.append(str(exc))
    try:
        import fitz  # type: ignore

        with fitz.open(str(path)) as document:
            return "\n\n".join(page.get_text("text") for page in list(document)[:80]).strip()
    except Exception as exc:  # pragma: no cover - dependency availability differs by deployment
        errors.append(str(exc))
    raise ValueError("PDF text extraction is unavailable: " + "; ".join(errors[:2]))


def _extract_xlsx_text(path: Path) -> str:
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    lines: list[str] = []
    try:
        for sheet in workbook.worksheets[:12]:
            lines.append(f"## Sheet: {sheet.title}")
            for row_index, row in enumerate(sheet.iter_rows(values_only=True)):
                if row_index >= 200:
                    lines.append("[sheet truncated]")
                    break
                lines.append("\t".join("" if cell is None else str(cell) for cell in row))
    finally:
        workbook.close()
    return "\n".join(lines)


def extract_attachment_text(path: Path) -> str:
    extension = path.suffix.lower()
    if extension == ".docx":
        text = _extract_docx_text(path)
    elif extension == ".pdf":
        text = _extract_pdf_text(path)
    elif extension == ".xlsx":
        text = _extract_xlsx_text(path)
    elif extension in _TEXT_EXTENSIONS | {".csv", ".tsv"}:
        text = path.read_text(encoding="utf-8", errors="replace")
    else:
        return ""
    return str(text or "").strip()[:MAX_ATTACHMENT_TEXT_CHARS]


def attachment_reference_text(attachments: Any) -> str:
    rows = attachments if isinstance(attachments, list) else []
    if not rows:
        return ""
    lines = ["[Attached files]"]
    for row in rows[:8]:
        if not isinstance(row, dict):
            continue
        lines.append(
            f"- {row.get('name') or Path(str(row.get('path') or '')).name}: "
            f"{row.get('mounted_path') or row.get('path')} ({row.get('kind') or 'file'})"
        )
    return "\n".join(lines)


def build_model_user_content(
    *,
    text: str,
    attachments: Any,
    project_path: str = "",
    worker_db_id: int = 0,
    hydrate: bool = True,
) -> str | list[dict[str, Any]]:
    rows = attachments if isinstance(attachments, list) else []
    reference = attachment_reference_text(rows)
    base_text = "\n\n".join(item for item in (str(text or "").strip(), reference) if item).strip()
    if not rows or not hydrate:
        return base_text

    text_sections: list[str] = []
    image_blocks: list[dict[str, Any]] = []
    total_text = 0
    for row in rows[:8]:
        if not isinstance(row, dict):
            continue
        relative_path = str(row.get("path") or "")
        if project_path:
            path = resolve_project_attachment_file(project_path=project_path, relative_path=relative_path)
        elif worker_db_id > 0:
            path = resolve_worker_attachment_file(worker_db_id=worker_db_id, relative_path=relative_path)
        else:
            continue
        kind = str(row.get("kind") or "")
        if kind == "image" and path.stat().st_size <= MAX_IMAGE_MODEL_BYTES:
            mime_type = str(row.get("mime_type") or mimetypes.guess_type(path.name)[0] or "image/png")
            data_url = f"data:{mime_type};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"
            image_blocks.append({"type": "image_url", "image_url": {"url": data_url, "detail": "auto"}})
            continue
        try:
            extracted = extract_attachment_text(path)
        except Exception as exc:
            extracted = f"[Could not extract text: {exc}]"
        if not extracted:
            continue
        remaining = MAX_TOTAL_ATTACHMENT_TEXT_CHARS - total_text
        if remaining <= 0:
            break
        clipped = extracted[:remaining]
        total_text += len(clipped)
        text_sections.append(f"[Content of {row.get('mounted_path') or relative_path}]\n{clipped}")

    combined_text = "\n\n".join([base_text, *text_sections]).strip()
    if not image_blocks:
        return combined_text
    return [{"type": "text", "text": combined_text or "Please inspect the attached image(s)."}, *image_blocks]
