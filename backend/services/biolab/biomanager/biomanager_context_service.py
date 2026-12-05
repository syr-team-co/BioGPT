import os

from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json
from backend.services.biolab.workspace.workspace_paths import ensure_biolab_dir, profile_path
from backend.services.files.file_meta_registry_service import (
    get_file_bundle_by_path,
    list_folder_files,
)
from backend.services.files.file_share_pack_context_service import build_share_pack_source_summary
from backend.services.shared.logging_service import get_logger, to_log_message

logger = get_logger(__name__)


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


def log_error(*parts):
    logger.error(to_log_message(*parts))


def _build_meta_lookup_path(project_path: str, storage_path: str, fallback_name: str = "") -> str:
    project_text = str(project_path or "").strip()
    storage_text = str(storage_path or "").strip()
    fallback_text = str(fallback_name or "").strip()
    if not project_text or not storage_text:
        return fallback_text
    try:
        rel_path = os.path.relpath(storage_text, project_text)
        if rel_path and not str(rel_path).startswith(".."):
            return str(rel_path).replace("\\", "/")
    except Exception:
        pass
    return storage_text or fallback_text


def generate_project_map_content(
    project_path,
    *,
    tool_get_file_tree,
    tool_get_meta_text,
    get_db_objects,
):
    """Generate Layer-1 project map markdown from file tree + optional notes."""
    log_info("[Map] Generating static map for:", project_path)

    try:
        tree_str = tool_get_file_tree(project_path)
    except Exception as e:
        tree_str = f"Error getting tree: {e}"

    data_summary_lines = []
    share_pack_lines = []
    try:
        files, _project_path = list_folder_files(project_path, limit=15, include_dirs=False)

        for f in files:
            storage_path = str((f or {}).get("storage_path", "") or "")
            if not storage_path or not os.path.exists(storage_path):
                continue
            if os.path.isdir(storage_path):
                continue
            if os.path.basename(storage_path).startswith("."):
                continue
            if str((f or {}).get("extension") or "").lower() in [".py", ".log", ".png", ".jpg", ".json", ".xml"]:
                continue

            lookup_path = _build_meta_lookup_path(
                project_path,
                storage_path,
                str((f or {}).get("file_name") or ""),
            )
            meta = tool_get_meta_text(project_path, lookup_path)
            low_meta = str(meta or "").lower()
            if not meta or "file not found" in low_meta:
                continue

            share_pack_summary = ""
            try:
                bundle = get_file_bundle_by_path(storage_path, auto_register=False)
                share_pack_summary = build_share_pack_source_summary(
                    bundle.get("data_text"),
                    file_name=str((f or {}).get("file_name") or ""),
                    compact=True,
                )
            except Exception as share_pack_err:
                log_warning("[Map] share pack summary failed:", share_pack_err)

            if "Parser not supported" in meta or "Parser failed" in meta:
                entry_str = f"- **{f.get('file_name')}**: parser failed"
            elif "Pending" in meta or "over time" in meta:
                entry_str = f"- **{f.get('file_name')}**: timeout/pending"
            else:
                clean_meta = meta.strip()
                formatted_meta = "\n".join(
                    [f"  > {line}" for line in clean_meta.split("\n") if line.strip()]
                )
                entry_str = f"- **{f.get('file_name')}**:\n{formatted_meta}"

            if share_pack_summary:
                entry_str += f"\n  > share_pack: {share_pack_summary}"
                share_pack_lines.append(f"- **{f.get('file_name')}**: {share_pack_summary}")

            data_summary_lines.append(entry_str)
    except Exception as e:
        data_summary_lines.append(f"Error reading meta: {e}")

    map_content = f"""
### Project Structure
{tree_str}

### Share Pack Imported Assets
{chr(10).join(share_pack_lines) if share_pack_lines else "(No Share Pack imports detected)"}

### Key Data Assets (Details)
{chr(10).join(data_summary_lines) if data_summary_lines else "(No analyzed data assets yet)"}
"""

    save_path = profile_path(project_path)
    try:
        ensure_biolab_dir(project_path)
        with open(save_path, "w", encoding="utf-8") as f:
            f.write(map_content)
        log_info("[Map] Saved to", save_path)
    except Exception as e:
        log_warning("[Map] Save failed:", e)

    return map_content


def get_layer3_route_summary(project_path, *, get_db_objects):
    """Read current plan and render a compact status summary."""
    try:
        plan_data = load_plan_json(project_path)
        if not plan_data:
            return "Mission Status: [IDLE] (No active plan yet)"
        nodes = plan_data.get("nodes", [])
        if not nodes:
            return "Mission Status: [IDLE] (Plan is empty)"

        summary = []
        for i, node in enumerate(nodes):
            status = node.get("status", "idle")
            label = node.get("label", f"Step {i + 1}")

            icon = "[PENDING]"
            if status in ["success", "SUCCEEDED", "COMPLETED"]:
                icon = "[DONE]"
            elif status == "running":
                icon = "[RUNNING]"
            elif status in ["error", "FAILED"]:
                icon = "[FAILED]"
            elif status == "idle":
                icon = "[IDLE]"

            outputs = node.get("outputs", [])
            out_str = ""
            if outputs:
                fnames = [os.path.basename(f) for f in outputs]
                out_str = f" -> Outputs: {', '.join(fnames)}"

            err_str = ""
            if status in ["error", "FAILED"]:
                err_log = node.get("error_log", "")[-100:].replace("\n", " ")
                err_str = f" [Error: {err_log}...]"

            summary.append(f"{icon} {label} ({status}){out_str}{err_str}")

        return "\n".join(summary)
    except Exception as e:
        return f"Mission Status Error: {str(e)}"
