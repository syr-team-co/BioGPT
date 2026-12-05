from __future__ import annotations

from typing import Any


def extract_share_pack_source_info(data_text: dict[str, Any] | None) -> dict[str, Any] | None:
    payload_json = dict((data_text or {}).get("payload_json") or {})
    if str(payload_json.get("meta_source") or "").strip() != "imported_biopack":
        return None

    import_manifest = payload_json.get("import_manifest") if isinstance(payload_json.get("import_manifest"), dict) else {}
    exported_from = payload_json.get("exported_from") if isinstance(payload_json.get("exported_from"), dict) else {}

    return {
        "meta_source": "imported_biopack",
        "pack_id": str(payload_json.get("import_pack_id") or import_manifest.get("pack_id") or "").strip(),
        "source_app": str(import_manifest.get("source_app") or "").strip(),
        "original_filename": str(import_manifest.get("original_filename") or "").strip(),
        "source_sha256": str(payload_json.get("source_sha256") or "").strip(),
        "pack_created_at": str(import_manifest.get("created_at") or "").strip(),
        "exported_project_name": str(exported_from.get("project_name") or "").strip(),
        "exported_original_path": str(exported_from.get("original_path") or "").strip(),
        "mime_type": str(import_manifest.get("mime_type") or "").strip(),
        "payload_size_bytes": int(import_manifest.get("payload_size_bytes") or 0),
    }


def build_share_pack_source_summary(
    data_text: dict[str, Any] | None,
    *,
    file_name: str | None = None,
    compact: bool = False,
) -> str:
    info = extract_share_pack_source_info(data_text)
    if not info:
        return ""

    file_label = str(file_name or info.get("original_filename") or "").strip()
    short_sha = str(info.get("source_sha256") or "").strip()
    if len(short_sha) > 12:
        short_sha = short_sha[:12] + "..."

    if compact:
        bits: list[str] = ["imported_via=biopack"]
        if file_label:
            bits.append(f"file={file_label}")
        if info.get("pack_id"):
            bits.append(f"pack_id={info['pack_id']}")
        if info.get("source_app"):
            bits.append(f"source_app={info['source_app']}")
        if short_sha:
            bits.append(f"sha256={short_sha}")
        if info.get("exported_project_name"):
            bits.append(f"exported_project={info['exported_project_name']}")
        bits.append("notes_ready=true")
        return " | ".join(bits)

    lines = ["====== Share Pack Source ======"]
    if file_label:
        lines.append(f"- File: {file_label}")
    lines.append("- Imported via: biopack")
    if info.get("pack_id"):
        lines.append(f"- Pack ID: {info['pack_id']}")
    if info.get("source_app"):
        lines.append(f"- Source App: {info['source_app']}")
    if short_sha:
        lines.append(f"- Source SHA256: {short_sha}")
    if info.get("pack_created_at"):
        lines.append(f"- Pack Created At: {info['pack_created_at']}")
    if info.get("exported_project_name"):
        lines.append(f"- Exported From Project: {info['exported_project_name']}")
    lines.append("- Notes Status: ready (imported with pack)")
    return "\n".join(lines)


def append_share_pack_source_summary(
    text: str | None,
    data_text: dict[str, Any] | None,
    *,
    file_name: str | None = None,
) -> str:
    base_text = str(text or "").strip()
    source_block = build_share_pack_source_summary(data_text, file_name=file_name, compact=False)
    if not source_block:
        return base_text
    if "====== Share Pack Source ======" in base_text:
        return base_text
    if not base_text:
        return source_block
    return f"{base_text}\n\n{source_block}"
