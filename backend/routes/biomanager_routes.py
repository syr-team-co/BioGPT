import json
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Optional

import redis
from flask import Blueprint, Response, jsonify, request, stream_with_context

from app_config import CONFIG
from backend.services.biolab.biomanager.biomanager_context_service import (
    generate_project_map_content,
    get_layer3_route_summary,
)
from backend.services.biolab.biomanager.biomanager_goal_service import (
    LEGACY_GOAL_FILE_NAMES,
    clear_goal_profile,
    load_goal_profile,
    save_goal_profile,
)
from backend.services.biolab.biomanager.biomanager_workflow_service import (
    tool_execute_next_task_impl,
)
from backend.services.biolab.workspace.workflow_run_bundle_service import clear_project_run_bundles
from backend.services.biolab.workspace.workspace_bundle_service import (
    delete_plan_json,
    load_plan_json,
    save_plan_json,
)
from backend.services.biolab.workspace.workspace_paths import (
    artifacts_path,
    biolab_dir,
    chat_history_path,
    execution_sessions_dir_path,
    goals_path,
    memory_summary_path,
    profile_path,
)
from backend.services.files.file_meta_registry_service import (
    get_file_bundle_by_path,
    get_folder_file_notes_entries,
    list_folder_files,
    resolve_project_path,
    upsert_file_record,
)
from backend.services.files.file_share_pack_context_service import append_share_pack_source_summary
from backend.services.metadata.metadata_freshness_service import (
    build_directory_live_snapshot_text,
    get_directory_tree_latest_mtime,
    is_directory_meta_stale,
)
from backend.services.shared.chat_history_archive_service import (
    append_compaction_event,
    append_history_message,
    clear_history_archive,
    read_history_messages,
    read_latest_compaction,
)
from backend.services.shared.logging_service import get_logger, to_log_message
from backend.services.shared.user_settings_service import build_primary_worker_context_text
from memory_core import get_memory_manager

logger = get_logger(__name__)
PROJECT_ROOT = str(Path(__file__).resolve().parents[2])


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


def log_error(*parts):
    logger.error(to_log_message(*parts))

# 閻庤鐭粻?Blueprint
biomanager_bp = Blueprint('biomanager', __name__, url_prefix='/api/biolab')

# =====================================================================
# 閻犺櫣绐炲璺哄閹﹤顔忛妷銉ュ緮闁告垼濮ら弳?
# =====================================================================
def get_clean_relative_path(abs_path, current_folder):
    """
    閻忓繐妫楀☉鎾剁帛濠р偓缂備焦绻傞悹铏圭獮閺夌偛搴婂☉鎾规濞村鈧敻鈧稓鑹惧銈呮贡濞蹭即寮介崷顓熺獥鐟滅増娲滃▓鎴︽儎缁嬭法鎹勭欢鐐哄Υ?
    缂備胶鍠嶇粩瀛樻姜瀹曞弶绋?Linux 濡炲瀛╅悧鎼佹儍閸曨剚鐏橀柡澶屽缁辨繈鐛捄鍝勵潱濞?./ 闁告挸绉剁槐鎴﹀Υ?
    濞撴艾顑? /mnt/f/BIOGPT/my_project/data.csv -> ./data.csv
    """
    rel = os.path.relpath(abs_path, current_folder)
    # 缂備胶鍠嶇粩瀛樻姜瀹曞弶绋?Linux 濡炲瀛╅悧鎼佸棘濠婂嫭娴?
    rel = rel.replace('\\', '/')
    # 缁绢厾绠藉ù?./ 鐎殿喒鍋撳?
    if not rel.startswith('./'):
        rel = './' + rel
    return rel

# === Redis 闂佹澘绉堕悿?===
try:
    redis_client = redis.Redis(
        host=CONFIG.redis_host,
        port=CONFIG.redis_port,
        db=CONFIG.redis_db,
        decode_responses=True,
    )
    redis_client.ping()
    log_info("[Redis] Connected successfully.")
except Exception as e:
    log_info(f"[Redis] Connection failed: {e}")
    redis_client = None

# =====================================================================
# 闁轰胶澧楀畵浣规償閹惧厖绱ｉ柛蹇撳槻閸ら亶寮?
# =====================================================================
def get_db_objects():
    return None, None, None, None, PROJECT_ROOT

def get_folder_meta_text(folder_path):
    """Return merged optional notes for all files in a folder."""
    if not folder_path:
        return "No folder selected."
    try:
        entries, _project_path = get_folder_file_notes_entries(folder_path, limit=20, include_dirs=False)
        entries = [
            item for item in entries
            if str(item.get("storage_path") or "").strip()
            and os.path.exists(str(item.get("storage_path") or ""))
            and os.path.isfile(str(item.get("storage_path") or ""))
            and not os.path.basename(str(item.get("storage_path") or "")).startswith(".")
        ]
        if not entries:
            return "No files found."

        text_list = [
            (
                f"[File: {entry.get('file_name')}]\n{entry.get('payload_char') or '(No notes)'}"
                + (
                    f"\n\n[Share Pack Source]\n{entry.get('share_pack_source_summary', '')}"
                    if str(entry.get("share_pack_source_summary") or "").strip()
                    else ""
                )
            )
            for entry in entries
        ]
        return "\n\n".join(text_list)
    except Exception as e:
        return f"Error reading notes: {str(e)}"


def get_current_plan_json(folder_path):
    """??????????????????????????????????Plan JSON"""
    if not folder_path:
        return "No plan yet."
    try:
        plan_data = load_plan_json(folder_path)
        if plan_data:
            return json.dumps(plan_data, ensure_ascii=False)
        return "No existing plan (Empty Canvas)."
    except Exception as e:
        return f"Error reading plan: {str(e)}"


# =====================================================================
# Function Calling 鐎规悶鍎遍崣璺ㄢ偓鍦仧楠炲洭宕欓懞銉︽
# =====================================================================

def _ensure_file_in_db(folder_path, rel_path):
    """Ensure a file record exists in registry and return it or None."""
    full_path = _resolve_file_path(folder_path, rel_path)
    if not os.path.exists(full_path):
        return None
    try:
        return upsert_file_record(full_path, sha256="auto_registered")
    except Exception as e:
        log_info(f"  ??????????[_ensure_file_in_db] Error: {e}")
        return None


def tool_scan_project(folder_path):
    """Force-refresh project map and return a short preview."""
    # 闁烩晛鐡ㄧ敮瀵告嫬閸愵亝鏆忛柣銏㈠枑閸ㄦ岸宕崇槐婵嬪礆闁垮鐓€ .biolab_profile.md
    content = generate_project_map(folder_path)
    return f"Project map refreshed (Layer 1). Preview:\n{content[:500]}..."


def tool_get_file_tree(folder_path):
    """Return a recursive text tree for the selected project folder."""
    if not folder_path or not os.path.isdir(folder_path):
        return f"Folder not found: {folder_path}"

    lines = []
    base_name = os.path.basename(folder_path.rstrip('/\\')) or folder_path
    lines.append(f"Project: {base_name}/")
    lines.append(
        f"Tip: paths below are relative to this folder. "
        f"Use them directly in get_meta_text/update_meta (do not prefix '{base_name}/')."
    )
    share_pack_cache: dict[str, bool] = {}

    def _walk(current_dir, prefix=""):
        try:
            entries = sorted(os.listdir(current_dir))
        except PermissionError:
            lines.append(f"{prefix}+- [permission denied]")
            return

        skip_dirs = {'.git', '__pycache__', '.ipynb_checkpoints', 'node_modules', '.biolab'}
        entries = [e for e in entries if e not in skip_dirs and not e.startswith('.')]

        for i, entry in enumerate(entries):
            full = os.path.join(current_dir, entry)
            is_last = i == len(entries) - 1
            connector = "- " if is_last else "+- "
            extension = "   " if is_last else "|  "

            if os.path.isdir(full):
                lines.append(f"{prefix}{connector}{entry}/")
                _walk(full, prefix + extension)
            else:
                try:
                    size = os.path.getsize(full)
                    if size > 1024 * 1024:
                        size_str = f" ({size / 1024 / 1024:.1f} MB)"
                    elif size > 1024:
                        size_str = f" ({size / 1024:.1f} KB)"
                    else:
                        size_str = f" ({size} B)"
                except Exception:
                    size_str = ""
                is_share_pack = share_pack_cache.get(full)
                if is_share_pack is None:
                    try:
                        bundle = get_file_bundle_by_path(full, auto_register=False)
                        data_text = bundle.get("data_text") if isinstance(bundle, dict) else None
                        payload_json = dict((data_text or {}).get("payload_json") or {})
                        is_share_pack = str(payload_json.get("meta_source") or "").strip() == "imported_biopack"
                    except Exception:
                        is_share_pack = False
                    share_pack_cache[full] = bool(is_share_pack)
                share_pack_suffix = " [Share Pack]" if is_share_pack else ""
                lines.append(f"{prefix}{connector}{entry}{size_str}{share_pack_suffix}")

    _walk(folder_path)

    if len(lines) > 200:
        lines = lines[:200]
        lines.append("... (truncated, 200+ entries)")

    return "\n".join(lines)

def _resolve_file_path(folder_path, file_name):
    """Resolve a project-relative file path, tolerating duplicated project folder prefixes."""
    full_path = os.path.join(folder_path, file_name)
    if os.path.exists(full_path):
        return full_path

    # 閻忓繑绻嗛惁顖炲储缂佹ê绔?file_name 濞戞挾鐟?folder_path 闁哄牃鍋撻柛姘凹缁斿鐥濞叉媽銇愰弴鐐村€抽梺鎻掔Т闁汇劌瀚晶鐘电磽閳?
    folder_basename = os.path.basename(folder_path.rstrip('/\\'))
    if folder_basename and file_name.startswith(folder_basename + '/'):
        stripped = file_name[len(folder_basename) + 1:]
        alt_path = os.path.join(folder_path, stripped)
        if os.path.exists(alt_path):
            return alt_path

    # 閻忓繑绻嗛惁?file_name 闁哄牓鐓╅悘蹇氶哺濡插摜绱掑┑鍡欐崉缁剁偤鎯冮崟顒€鍓伴柛?
    if (
        (os.path.isabs(file_name) or bool(re.match(r"^[a-zA-Z]:[\\/]", str(file_name or "").strip())))
        and os.path.exists(file_name)
    ):
        return file_name

    # 闂侇喗鍨濈粭澶屾偘鐏炶姤鐨戦弶鈺傛煥濞叉牠宕㈤悢鐑藉箯閸忕厧澶嶉悹铏圭獮闁挎稑鐗愰悹瀣暟閺併倝寮憴鍕撻梺鎸庣懕缁?
    return full_path


def _build_meta_lookup_path(folder_path, storage_path, fallback_name=""):
    folder_text = str(folder_path or "").strip()
    storage_text = str(storage_path or "").strip()
    fallback_text = str(fallback_name or "").strip()
    if not folder_text or not storage_text:
        return fallback_text
    try:
        rel_path = os.path.relpath(storage_text, folder_text)
        if rel_path and not str(rel_path).startswith(".."):
            return str(rel_path).replace("\\", "/")
    except Exception:
        pass
    return storage_text or fallback_text


def tool_get_meta_text(folder_path, file_name, *, auto_refresh_on_stale=False):
    """Get optional notes for a file. Notes are helpful context but are not required."""
    full_path = _resolve_file_path(folder_path, file_name)

    if not os.path.exists(full_path):
        return f"File not found: {full_path}"

    if auto_refresh_on_stale and os.path.isfile(full_path):
        try:
            full_text_context = build_primary_worker_context_text(full_path)
            if full_text_context:
                bundle = get_file_bundle_by_path(full_path, auto_register=True)
                return append_share_pack_source_summary(
                    full_text_context,
                    bundle.get("data_text"),
                    file_name=str((bundle.get("file") or {}).get("file_name") or file_name or ""),
                )
        except Exception as route_err:
            log_warning("  [get_file_notes] full-text routing check failed:", route_err)

    try:
        file_record = _ensure_file_in_db(folder_path, file_name)
        if not file_record:
            return f"Cannot ensure file record: {file_name}"

        bundle = get_file_bundle_by_path(full_path, auto_register=True)
        notes = bundle.get("file_notes")

        if notes and str(notes.get("payload_char") or "").strip():
            return append_share_pack_source_summary(
                notes.get("payload_char"),
                bundle.get("data_text"),
                file_name=str((bundle.get("file") or {}).get("file_name") or file_name or ""),
            )

        return "No file notes recorded yet. Notes are optional; continue with the live file content and project context."

    except Exception as e:
        return f"Error reading notes: {str(e)}"

def tool_update_meta(folder_path, file_name):
    """Legacy no-op: AI metadata generation has been removed."""
    return "AI metadata generation has been removed. Use optional file notes only when they are helpful."



def tool_execute_next_task(current_folder, task_id=None):
    return tool_execute_next_task_impl(current_folder, task_id, get_db_objects=get_db_objects)


# =====================================================================
# SSE 鐎规悶鍎遍崣鍧楀礄閼恒儲娈?
# =====================================================================

def sse_event(event_type, data):
    """Build an SSE event payload line."""
    payload = {"type": event_type, "data": data}
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


# =====================================================================
# Redis 鐎规悶鍎遍崣鍧楀礄閼恒儲娈?
# =====================================================================

def get_redis_key(folder_path):
    return f"biolab:history:{folder_path}"


def get_json_file_path(folder_path):
    return chat_history_path(folder_path)


def _folder_path_variants(folder_path):
    """Return equivalent path variants for robust cleanup."""
    raw = str(folder_path or "").strip()
    if not raw:
        return set()

    variants = set()
    variants.add(raw)
    variants.add(raw.replace("\\", "/"))
    variants.add(raw.replace("/", "\\"))

    try:
        variants.add(os.path.abspath(raw))
    except Exception:
        pass
    try:
        variants.add(os.path.realpath(raw))
    except Exception:
        pass

    m = re.match(r"^/mnt/([a-zA-Z])/(.*)$", raw)
    if m:
        drive, rest = m.groups()
        rest_win = rest.replace("/", "\\")
        variants.add(f"{drive.upper()}:\\{rest_win}")

    m2 = re.match(r"^([a-zA-Z]):[\\/](.*)$", raw)
    if m2:
        drive, rest = m2.groups()
        rest_unix = rest.replace("\\", "/")
        variants.add(f"/mnt/{drive.lower()}/{rest_unix}")

    cleaned = set()
    for p in variants:
        p = str(p).strip()
        if p:
            cleaned.add(p.rstrip("/\\"))
    return cleaned


def get_history_smart(folder_path):
    if not folder_path:
        return []
    return read_history_messages(folder_path)


def append_message_to_redis(folder_path, message_obj):
    if not folder_path or not isinstance(message_obj, dict):
        return
    append_history_message(folder_path, message_obj, source="biomanager")


def load_latest_compaction_record(folder_path):

    return read_latest_compaction(folder_path)


def append_compaction_record(
    folder_path,
    *,
    summary,
    first_kept_message_id,
    source_message_ids=None,
    tokens_before=None,
    tokens_after=None,
):
    append_compaction_event(
        folder_path,
        summary=summary,
        first_kept_message_id=first_kept_message_id,
        source_message_ids=source_message_ids or [],
        tokens_before=tokens_before,
        tokens_after=tokens_after,
    )


# =====================================================================
# API: 闁兼儳鍢茶ぐ鍥储閸℃钑夐悹浣规緲缂?
# =====================================================================
@biomanager_bp.route('/history', methods=['GET'])
def get_history_endpoint():
    folder_path = request.args.get('folder')
    if not folder_path:
        return jsonify({"code": 404, "data": []})
    history = get_history_smart(folder_path)
    return jsonify({"code": 200, "data": history})


# =====================================================================
# API: 闁归潧顑呮慨鈺傜┍濠靛棛鎽?
# =====================================================================
@biomanager_bp.route('/long_term_goals', methods=['GET'])
def get_long_term_goals_endpoint():
    folder = (request.args.get('folder') or '').strip()
    if not folder:
        return jsonify({"code": 400, "msg": "Missing folder"}), 400
    if not os.path.isdir(folder):
        return jsonify({"code": 400, "msg": f"Invalid folder: {folder}"}), 400
    try:
        payload = load_goal_profile(folder)
        return jsonify({"code": 200, "msg": "ok", "data": payload})
    except Exception as e:
        return jsonify({"code": 500, "msg": str(e)}), 500


@biomanager_bp.route('/long_term_goals', methods=['POST'])
def save_long_term_goals_endpoint():
    data = request.get_json() or {}
    folder = str(data.get('folder') or '').strip()
    if not folder:
        return jsonify({"code": 400, "msg": "Missing folder"}), 400
    if not os.path.isdir(folder):
        return jsonify({"code": 400, "msg": f"Invalid folder: {folder}"}), 400

    goals = data.get('goals')
    try:
        payload = save_goal_profile(folder, goals)
        return jsonify({"code": 200, "msg": "saved", "data": payload})
    except Exception as e:
        return jsonify({"code": 500, "msg": str(e)}), 500


# =====================================================================
# API: 婵炴挸鎳樺▍搴ｆ媼閺夎法绠?
# =====================================================================
@biomanager_bp.route('/clear_memory', methods=['POST'])
def clear_memory_endpoint():
    data = request.get_json()
    folder = data.get('folder')
    if not folder:
        return jsonify({"code": 400, "msg": "Missing folder"})

    log_info(f"[Clear Memory] Request for: {folder}")
    folder_variants = _folder_path_variants(folder) or {folder}

    # 1. Clear Redis keys for all path variants.
    if redis_client:
        try:
            keys_to_delete = set()
            for p in folder_variants:
                keys_to_delete.add(get_redis_key(p))
                keys_to_delete.add(f"project_flow_legacy:history:{p}")
                keys_to_delete.add(f"allocator:history:{p}")  # legacy key from removed planner
            if keys_to_delete:
                redis_client.delete(*list(keys_to_delete))
        except Exception as e:
            log_info(f"   - Redis cleanup error: {e}")

    # 2. Clear on-disk chat snapshot for all path variants.
    for p in folder_variants:
        json_path = get_json_file_path(p)
        if os.path.exists(json_path):
            try:
                os.remove(json_path)
            except Exception:
                pass
        clear_history_archive(p)
        summary_path = memory_summary_path(p)
        if summary_path and os.path.exists(summary_path):
            try:
                os.remove(summary_path)
            except Exception:
                pass

        # Also clear long-term goal profile files.
        try:
            goal_paths = [goals_path(p)]
            for legacy_name in LEGACY_GOAL_FILE_NAMES:
                goal_paths.append(os.path.join(p, legacy_name))
            for goal_path in goal_paths:
                if os.path.exists(goal_path):
                    os.remove(goal_path)
            clear_goal_profile(p)
        except Exception as e:
            log_info(f"   - Goal profile cleanup error: {e}")

    # 3. Clear vector memory.
    try:
        mm = get_memory_manager()
        if hasattr(mm, 'delete_project_memory'):
            for p in folder_variants:
                mm.delete_project_memory(p)
    except Exception as e:
        log_info(f"   - ChromaDB error: {e}")

    # 4. Clear worker team roster from plan.json.
    for p in folder_variants:
        try:
            plan_data = load_plan_json(p)
            if isinstance(plan_data, dict) and plan_data.get("team_roster"):
                plan_data["team_roster"] = []
                save_plan_json(p, plan_data)
        except Exception as e:
            log_info(f"   - Roster cleanup error: {e}")

    return jsonify({"code": 200, "msg": "All memories cleared."})


@biomanager_bp.route('/reset_project_state', methods=['POST'])
def reset_project_state_endpoint():
    """Reset project-local BioLab state, including the protected .biolab control directory.

    FileManager intentionally refuses direct deletion of .biolab so users cannot
    accidentally corrupt active BioLab runtime state. This endpoint is the explicit
    BioLab-owned reset path for starting a project over while leaving user data
    files in the project folder untouched.
    """
    data = request.get_json(silent=True) or {}
    folder = str(data.get('folder') or '').strip()
    if not folder:
        return jsonify({"code": 400, "msg": "Missing folder"}), 400

    log_info(f"[Reset Project State] Request for: {folder}")
    folder_variants = _folder_path_variants(folder) or {folder}
    path_list = [str(p).strip() for p in folder_variants if str(p).strip()]

    redis_keys_deleted = 0
    if redis_client:
        try:
            keys_to_delete = set()
            for p in folder_variants:
                keys_to_delete.add(get_redis_key(p))
                keys_to_delete.add(f"project_flow_legacy:history:{p}")
                keys_to_delete.add(f"allocator:history:{p}")
            if keys_to_delete:
                redis_keys_deleted = int(redis_client.delete(*list(keys_to_delete)) or 0)
        except Exception as e:
            log_info(f"   - Redis cleanup error: {e}")

    vector_projects_deleted = 0
    try:
        mm = get_memory_manager()
        if hasattr(mm, 'delete_project_memory'):
            for p in folder_variants:
                mm.delete_project_memory(p)
                vector_projects_deleted += 1
    except Exception as e:
        log_info(f"   - ChromaDB cleanup error: {e}")

    biolab_dirs_deleted = 0
    files_deleted = 0
    for p in folder_variants:
        try:
            clear_history_archive(p)
        except Exception as e:
            log_info(f"   - History archive cleanup error: {e}")
        try:
            clear_goal_profile(p)
        except Exception as e:
            log_info(f"   - Goal profile cleanup error: {e}")
        bd = biolab_dir(p)
        if bd and os.path.isdir(bd):
            try:
                # Count best-effort for operator feedback before removal.
                for _root, _dirs, _files in os.walk(bd):
                    files_deleted += len(_files)
                shutil.rmtree(bd, ignore_errors=False)
                biolab_dirs_deleted += 1
            except Exception as e:
                log_info(f"   - .biolab cleanup error for {bd}: {e}")

    return jsonify({
        "code": 200,
        "msg": "Project BioLab state reset.",
        "data": {
            "paths": path_list,
            "redis_keys_deleted": redis_keys_deleted,
            "vector_projects_deleted": vector_projects_deleted,
            "biolab_dirs_deleted": biolab_dirs_deleted,
            "files_deleted": files_deleted,
        },
    })


# =====================================================================
# API: 婵炴挸鎳樺▍?Plan
# =====================================================================
@biomanager_bp.route('/clear_plan', methods=['POST'])
def clear_plan_endpoint():
    data = request.get_json(silent=True) or {}
    folder = data.get('folder')
    if not folder:
        return jsonify({"code": 400, "msg": "Missing folder"})

    log_info(f"[Clear Plan] Request for: {folder}")
    try:
        folder_variants = _folder_path_variants(folder) or {folder}
        path_list = [str(p).strip() for p in folder_variants if str(p).strip()]
        cleared_runs = 0
        deleted_files = 0

        for p in folder_variants:
            if delete_plan_json(p):
                deleted_files += 1

            artifacts_file = artifacts_path(p)
            if artifacts_file and os.path.exists(artifacts_file):
                try:
                    os.remove(artifacts_file)
                    deleted_files += 1
                except Exception:
                    pass

            run_report = clear_project_run_bundles(p)
            cleared_runs += int(run_report.get("run_count") or 0)

            # Clear execution session kernel state so the next run starts fresh
            sessions_dir = execution_sessions_dir_path(p)
            if sessions_dir and os.path.isdir(sessions_dir):
                try:
                    shutil.rmtree(sessions_dir, ignore_errors=True)
                    deleted_files += 1
                except Exception:
                    pass

        return jsonify(
            {
                "code": 200,
                "msg": "Plan cleared.",
                "data": {
                    "paths": path_list,
                    "cleared_runs": cleared_runs,
                    "deleted_files": deleted_files,
                },
            }
        )
    except Exception as e:
        return jsonify({"code": 500, "msg": str(e)})


# =====================================================================
# API: 闁煎嘲袟闁告帡鏀遍弻濠囧礂閸愨晜娈堕柟?
# =====================================================================
@biomanager_bp.route('/refresh_meta', methods=['POST'])
def refresh_meta_endpoint():
    """Legacy endpoint kept for compatibility after AI metadata removal."""
    return jsonify({"code": 410, "msg": "AI metadata generation has been removed. Use optional file notes instead."}), 410


def trigger_meta_refresh(folder: Optional[str], files: Optional[list]) -> dict:
    """Legacy helper kept for compatibility after AI metadata removal."""
    return {"ok": False, "code": 410, "msg": "AI metadata generation has been removed. Use optional file notes instead."}


# =====================================================================
# API: ?????????????????(??????????????????)
# =====================================================================
@biomanager_bp.route('/init_context_stream', methods=['GET'])
def init_context_stream():
    """
    Stream context initialization status, build/update Layer-1 project profile,
    and return progress via SSE.
    """
    folder = request.args.get('folder', '').strip()

    def generate():
        if not folder or not os.path.isdir(folder):
            yield sse_event("progress", f"Invalid folder: {folder}")
            yield sse_event("done", "Initialization finished with invalid folder.")
            return

        log_info(f"[Stream Init] Starting for: {folder}")

        profile_md_path = profile_path(folder)
        if os.path.exists(profile_md_path):
            file_mtime = os.path.getmtime(profile_md_path)
            age_seconds = time.time() - file_mtime
            # Fast path: do not recursively scan the whole project just to validate
            # a fresh profile. On artifact-heavy BioLab projects this mtime walk can
            # block the eventlet backend and make unrelated AI Chat requests wait.
            if age_seconds < 3600:
                yield sse_event("progress", "Using cached project map (<1h old)...")
                yield sse_event("done", "BioLab project context initialized (cached).")
                return
            latest_tree_mtime = get_directory_tree_latest_mtime(folder)
            if latest_tree_mtime <= file_mtime:
                yield sse_event("progress", "Using cached project map...")
                yield sse_event("done", "BioLab project context initialized (cached).")
                return

        yield sse_event("progress", "Scanning file tree...")
        time.sleep(0.5)
        try:
            tree_str = tool_get_file_tree(folder)
            yield sse_event("progress", "File tree scan complete.")
        except Exception as e:
            tree_str = f"Error: {e}"
            yield sse_event("progress", f"File tree scan failed: {e}")

        data_summary_lines = []
        try:
            files, _project_path = list_folder_files(folder, limit=15, include_dirs=False)
            total_files = len(files)
            for i, f in enumerate(files):
                storage_path = str((f or {}).get("storage_path") or "")
                if not storage_path or not os.path.exists(storage_path):
                    continue
                if os.path.isdir(storage_path):
                    continue
                if os.path.basename(storage_path).startswith("."):
                    continue
                if str((f or {}).get("extension") or "").lower() in ['.py', '.log', '.png', '.jpg', '.json', '.xml']:
                    continue
                yield sse_event("progress", f"Reading optional notes ({i+1}/{total_files}): {f.get('file_name')}...")
                lookup_path = _build_meta_lookup_path(
                    folder,
                    storage_path,
                    str(f.get('file_name') or ''),
                )
                meta = tool_get_meta_text(folder, lookup_path)

                if not meta or "File not found:" in meta:
                    continue

                if "Parser not supported" in meta or "Parser failed" in meta:
                    entry_str = f"- **{f.get('file_name')}**: parser failed"
                elif "over time" in meta or "Pending" in meta:
                    entry_str = f"- **{f.get('file_name')}**: timeout/pending"
                else:
                    clean_meta = meta.strip()
                    formatted_meta = "\n".join([f"  > {line}" for line in clean_meta.split('\n') if line.strip()])
                    entry_str = f"- **{f.get('file_name')}**:\n{formatted_meta}"

                data_summary_lines.append(entry_str)
        except Exception as e:
            yield sse_event("progress", f"Metadata summary failed: {e}")

        yield sse_event("progress", "Generating Layer-1 project profile...")
        map_content = f"""
### Project Structure
{tree_str}

### Key Data Assets (Details)
{chr(10).join(data_summary_lines) if data_summary_lines else "(No analyzed data assets yet)"}
"""
        save_path = profile_path(folder)
        try:
            with open(save_path, "w", encoding="utf-8") as f:
                f.write(map_content)
            yield sse_event("progress", "Project profile saved.")
        except Exception as e:
            yield sse_event("progress", f"Failed to save project profile: {e}")

        yield sse_event("done", "BioLab project context initialization complete.")

    return Response(stream_with_context(generate()), mimetype='text/event-stream')


# =====================================================================
# API: Legacy project chat - removed in worker-centered BioLab
# =====================================================================
@biomanager_bp.route('/chat', methods=['POST'])
def chat_with_pi_removed():
    return jsonify({
        "code": 410,
        "msg": "Legacy project chat has been removed. Use Worker chat and Project Flow instead.",
        "data": {
            "replacement": "/api/worker/chat",
            "project_flow": "/api/biolab/project-flow/plan",
        },
    }), 410




def _safe_move_project_path_to_trash(project_root: Path, rel_path: str, trash_stamp: str) -> str | None:
    rel = str(rel_path or "").strip().lstrip("/\\")
    if not rel or "\x00" in rel:
        return None
    path_obj = Path(rel)
    if path_obj.is_absolute() or any(part == ".." for part in path_obj.parts):
        return None
    target = (project_root / path_obj).resolve()
    try:
        target.relative_to(project_root)
    except ValueError:
        return None
    if not target.exists():
        return None
    trash_target = project_root / ".trash" / trash_stamp / path_obj
    trash_target.parent.mkdir(parents=True, exist_ok=True)
    final_target = trash_target
    counter = 1
    while final_target.exists():
        final_target = trash_target.with_name(f"{trash_target.stem}.{counter}{trash_target.suffix}")
        counter += 1
    shutil.move(str(target), str(final_target))
    return str(final_target.relative_to(project_root))


def _node_output_candidates(node: dict) -> list[str]:
    candidates: list[str] = []
    for key in ("outputs", "output_files", "artifacts"):
        raw = node.get(key)
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str):
                    candidates.append(item)
                elif isinstance(item, dict):
                    for k in ("path", "file", "file_path", "relative_path"):
                        if item.get(k):
                            candidates.append(str(item.get(k)))
                            break
        elif isinstance(raw, str):
            candidates.append(raw)
    output_dir = str(node.get("output_dir") or node.get("outputs_dir") or "").strip()
    if output_dir:
        candidates.append(output_dir)
    node_id = str(node.get("id") or "").strip()
    if node_id:
        candidates.append(f"outputs/{node_id}")
    # Keep order while deduplicating.
    seen = set()
    result = []
    for item in candidates:
        clean = str(item or "").strip()
        if not clean or clean in seen:
            continue
        seen.add(clean)
        result.append(clean)
    return result


def tool_delete_task_node(current_folder: str, node_id: str, include_downstream: bool = False) -> tuple[dict | None, str]:
    project_root = Path(resolve_project_path(current_folder)).resolve()
    plan_data = load_plan_json(str(project_root))
    if not isinstance(plan_data, dict):
        return None, "No active BioLab plan found."
    nodes = plan_data.get("nodes") if isinstance(plan_data.get("nodes"), list) else []
    target_id = str(node_id or "").strip()
    if not target_id:
        return None, "Missing required argument: node_id"
    node_map = {str(n.get("id") or "").strip(): n for n in nodes if isinstance(n, dict)}
    if target_id not in node_map:
        return None, f"Task node not found: {target_id}"

    successor_map: dict[str, set[str]] = {}
    for edge in plan_data.get("edges") or []:
        if not isinstance(edge, dict):
            continue
        src = str(edge.get("from") or edge.get("source") or "").strip()
        dst = str(edge.get("to") or edge.get("target") or "").strip()
        if src and dst:
            successor_map.setdefault(src, set()).add(dst)
    for node in nodes:
        if not isinstance(node, dict):
            continue
        nid = str(node.get("id") or "").strip()
        deps = node.get("dependencies") or []
        if isinstance(deps, list):
            for dep in deps:
                dep_id = str(dep or "").strip()
                if dep_id and nid:
                    successor_map.setdefault(dep_id, set()).add(nid)

    downstream: set[str] = set()
    stack = list(successor_map.get(target_id, set()))
    while stack:
        cur = stack.pop()
        if cur in downstream:
            continue
        downstream.add(cur)
        stack.extend(list(successor_map.get(cur, set())))
    if downstream and not include_downstream:
        labels = []
        for did in sorted(downstream):
            dn = node_map.get(did) or {}
            labels.append(f"{did} ({dn.get('label') or dn.get('step_name') or 'untitled'})")
        return None, "Refusing to delete because downstream task nodes depend on it: " + ", ".join(labels) + ". Ask to delete downstream too if that is intended."

    delete_ids = {target_id} | (downstream if include_downstream else set())
    delete_nodes = [n for n in nodes if isinstance(n, dict) and str(n.get("id") or "").strip() in delete_ids]
    trash_stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    moved_outputs: list[str] = []
    for node in delete_nodes:
        for candidate in _node_output_candidates(node):
            moved = _safe_move_project_path_to_trash(project_root, candidate, trash_stamp)
            if moved:
                moved_outputs.append(moved)

    plan_data["nodes"] = [n for n in nodes if not (isinstance(n, dict) and str(n.get("id") or "").strip() in delete_ids)]
    if isinstance(plan_data.get("edges"), list):
        plan_data["edges"] = [
            e for e in plan_data.get("edges") or []
            if not (
                isinstance(e, dict)
                and (str(e.get("from") or e.get("source") or "").strip() in delete_ids
                     or str(e.get("to") or e.get("target") or "").strip() in delete_ids)
            )
        ]
    for node in plan_data.get("nodes") or []:
        if isinstance(node, dict) and isinstance(node.get("dependencies"), list):
            node["dependencies"] = [dep for dep in node.get("dependencies") or [] if str(dep or "").strip() not in delete_ids]

    save_plan_json(str(project_root), plan_data)
    summary = f"Deleted task node(s): {', '.join(sorted(delete_ids))}."
    if moved_outputs:
        summary += " Moved outputs to trash: " + ", ".join(moved_outputs)
    else:
        summary += " No existing output files/directories were found to move."
    summary += " Final response rule: confirm this deletion only; do not ask unrelated follow-up deletion questions unless deletion was blocked."
    return plan_data, summary

def tool_delete_project_artifact(current_folder: str, artifact_path: str) -> str:
    """Move a generated project artifact to project-local .trash instead of deleting permanently."""
    project_root = Path(resolve_project_path(current_folder)).resolve()
    rel = str(artifact_path or "").strip().lstrip("/\\")
    if not rel:
        return "Missing required argument: path"
    if "\x00" in rel:
        return "Invalid path."
    rel_path = Path(rel)
    if rel_path.is_absolute() or any(part == ".." for part in rel_path.parts):
        return "Refusing to delete paths outside the current project."
    if rel_path.parts and str(rel_path.parts[0]).startswith("."):
        return "Refusing to delete hidden/system project files."

    allowed_roots = {"outputs", "artifacts", "results", "figures", "plots", "reports"}
    allowed_suffixes = {".md", ".txt", ".csv", ".tsv", ".json", ".html", ".pdf", ".png", ".jpg", ".jpeg", ".svg", ".webp", ".xlsx", ".h5ad", ".rds", ".ipynb", ".log"}
    first_part = rel_path.parts[0] if rel_path.parts else ""
    suffix = rel_path.suffix.lower()
    if first_part not in allowed_roots and suffix not in allowed_suffixes:
        return "Refusing to delete this path because it does not look like a generated artifact/output file."

    target = (project_root / rel_path).resolve()
    try:
        target.relative_to(project_root)
    except ValueError:
        return "Refusing to delete paths outside the current project."
    if not target.exists():
        return f"Artifact not found: {rel}"
    if not target.is_file():
        return "Refusing to delete directories. Please delete files one by one."

    trash_root = project_root / ".trash" / datetime.now().strftime("%Y%m%d_%H%M%S")
    trash_target = trash_root / rel_path
    trash_target.parent.mkdir(parents=True, exist_ok=True)
    counter = 1
    final_target = trash_target
    while final_target.exists():
        final_target = trash_target.with_name(f"{trash_target.stem}.{counter}{trash_target.suffix}")
        counter += 1
    shutil.move(str(target), str(final_target))
    return f"Moved artifact to trash: {rel} -> {final_target.relative_to(project_root)}"

def _execute_tool(tool_name, tool_args, current_folder, execution_mode="auto"):
    """
    闁告帒妫楄ぐ鍌炵嵁閼搁潧鈷旈悶娑樿嫰娴兼劙宕楅悿顖滄闁活潿鍔婇埀?
    闁稿繑婀圭划顒€顔忛妷銉ュ緮閺夆晜鏌ㄥú鏍偓娑欘殘濞戞挸鐪伴埀?
    """
    try:
        if tool_name == "scan_project":
            return tool_scan_project(current_folder)

        elif tool_name == "get_file_tree":
            return tool_get_file_tree(current_folder)

        elif tool_name == "get_meta_text":
            file_name = tool_args.get("file_name", "")
            if not file_name:
                return "Missing required argument: file_name"
            return tool_get_meta_text(current_folder, file_name, auto_refresh_on_stale=True)

        elif tool_name == "update_meta":
            file_name = tool_args.get("file_name", "")
            if not file_name:
                return "Missing required argument: file_name"
            return tool_update_meta(current_folder, file_name)

        elif tool_name == "recruit_worker":
            worker_type = str(tool_args.get("worker_type", "") or "").strip()
            if not worker_type:
                return None, "Missing required argument: worker_type"
            worker_name = str(tool_args.get("worker_name", "") or "").strip()
            persona_prompt = str(tool_args.get("persona_prompt", "") or "").strip()
            from backend.routes.worker_routes import recruit_worker_to_project

            recruit_result = recruit_worker_to_project(
                current_folder=current_folder,
                worker_type=worker_type,
                worker_name=worker_name or None,
                persona_prompt=persona_prompt or None,
                binding_source="new",
            )
            if not recruit_result.get("ok"):
                return None, str(recruit_result.get("msg") or "Failed to recruit worker")
            summary = (
                f"Recruited worker '{recruit_result.get('worker_name')}' "
                f"(type={recruit_result.get('worker_type')}, id={recruit_result.get('worker_id')}, "
                f"roster_entry_id={recruit_result.get('roster_entry_id')})."
            )
            return recruit_result.get("plan"), summary

        elif tool_name == "execute_next_task":
            task_id = tool_args.get("task_id", None)
            result_text, node_info = tool_execute_next_task(current_folder, task_id)
            return result_text

        elif tool_name == "delete_project_artifact":
            artifact_path = tool_args.get("path", "")
            if not artifact_path:
                return "Missing required argument: path"
            return tool_delete_project_artifact(current_folder, artifact_path)

        elif tool_name == "delete_task_node":
            task_node_id = tool_args.get("node_id", "")
            if not task_node_id:
                return None, "Missing required argument: node_id"
            include_downstream = bool(tool_args.get("include_downstream", False))
            return tool_delete_task_node(current_folder, task_node_id, include_downstream=include_downstream)

        else:
            return f"Unknown tool: {tool_name}"

    except Exception as e:
        return f"Tool execution failed ({tool_name}): {str(e)}"


# =====================================================================
# 妫ｅ啫缍€闁?Layer 1 Generator - 闂傚牊鐟﹂埀顑跨窔閵嗗秹鎯勫﹢鎾炊?
# =====================================================================
def generate_project_map(project_path):
    return generate_project_map_content(
        project_path,
        tool_get_file_tree=tool_get_file_tree,
        tool_get_meta_text=tool_get_meta_text,
        get_db_objects=get_db_objects,
    )


# =====================================================================
# 妫ｅ唭?Layer 3 Reader - 閻庝絻澹堥崺鍛崉閸?(閻庡湱鍋炲鍌涚鐠囨彃顫ら柣妯垮煐閳?
# =====================================================================
def get_layer3_route(project_path):
    return get_layer3_route_summary(project_path, get_db_objects=get_db_objects)
