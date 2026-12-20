from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_file

from app_config import CONFIG
from backend.repositories import user_path_repository
from backend.services.aichat.image_artifact_service import (
    public_artifact_payload,
    save_fig_notes_for_path,
)
from backend.services.files import file_result_service, windows_folders
from backend.services.mapcore.store import MapCoreConflict
from backend.services.files.chat_attachment_service import (
    resolve_project_attachment_file,
    save_project_attachment,
)
from backend.services.files.file_meta_registry_service import (
    delete_records_by_path,
    get_file_record_by_path,
    save_file_notes,
    upsert_file_record,
)
from backend.services.files.file_result_service import get_file_preview_impl, serve_docx_preview_impl, serve_public_file_impl
from backend.services.files.file_service import calculate_file_hash
from backend.services.files.output_bundle_service import build_output_bundle
from backend.services.files.project_collections import with_project_collections
from backend.services.shared.logging_service import get_logger, to_log_message
from util import delete_recursive, final_data, secure_filename, traverse_directory

files_bp = Blueprint('files', __name__)
logger = get_logger(__name__)


def log_info(*parts):
    logger.info(to_log_message(*parts))


def log_warning(*parts):
    logger.warning(to_log_message(*parts))


def log_error(*parts):
    logger.error(to_log_message(*parts))

BASE_DIR = str(Path(__file__).resolve().parents[2])
FILES_DIR = os.path.join(BASE_DIR, 'files')
LOGS_DIR = os.path.join(BASE_DIR, 'logs')
FILE_URL_PREFIX = CONFIG.file_base_url
MAX_FAST_HASH_BYTES = 100 * 1024 * 1024


def update_default_path_by_username(username, new_path):
    return user_path_repository.update_default_file_path(username, new_path)


def get_fault_file_path_by_username(username: str):
    value = user_path_repository.get_default_file_path(username)
    text = str(value or "").strip()
    return _to_local_host_path(text) or FILES_DIR


def _sync_file_result_service_config() -> None:
    """Keep route-level test monkeypatches and file result helpers in sync."""
    file_result_service.BASE_DIR = BASE_DIR
    file_result_service.FILES_DIR = FILES_DIR
    file_result_service.LOGS_DIR = LOGS_DIR
    file_result_service.FILE_URL_PREFIX = FILE_URL_PREFIX
    file_result_service.get_fault_file_path_by_username = get_fault_file_path_by_username


def _is_windows_abs_path(value: str) -> bool:
    text = str(value or "").strip()
    return bool(re.match(r"^[a-zA-Z]:[\\/]", text))


def _trigger_project_map_refresh(folder_path: str, *, source: str) -> None:
    try:
        from backend.routes.biomanager_routes import generate_project_map

        generate_project_map(folder_path)
    except Exception as exc:
        log_warning(f"[{source}] Project map hook failed: {exc}")


def _windows_to_wsl_path(path: str) -> str:
    text = str(path or "").strip()
    match = re.match(r"^([a-zA-Z]):[\\/](.*)$", text)
    if not match:
        return text
    drive, rest = match.groups()
    rest_wsl = rest.replace("\\", "/")
    return f"/mnt/{drive.lower()}/{rest_wsl}"


def _to_local_host_path(path: str) -> str:
    text = str(path or "").strip()
    if not text:
        return text
    if _is_windows_abs_path(text):
        return _windows_to_wsl_path(text)
    if text.startswith("./"):
        return os.path.join(BASE_DIR, text[2:])
    return text


def _normalize_storage_path(value: str) -> str:
    return str(value or "").replace("\\", "/").rstrip("/")


def _is_biolab_control_path(path_value: str) -> bool:
    """True when a path targets BioLab project control state.

    Project metadata under `.biolab` drives plans, worker cards, worker chat,
    run bundles, and prompt snapshots. The generic file manager must not delete
    it; dedicated BioLab reset/clear endpoints should be used for intentional
    state resets.
    """
    normalized = _normalize_storage_path(os.path.abspath(_to_local_host_path(path_value)))
    parts = [part for part in normalized.split("/") if part]
    return ".biolab" in parts


@files_bp.route('/file/files/<path:subpath>', methods=['GET'])
def serve_public_file(subpath):
    _sync_file_result_service_config()
    return serve_public_file_impl(subpath)


@files_bp.route('/api/files/preview', methods=['GET'])
def get_file_preview():
    _sync_file_result_service_config()
    path = request.args.get('path')
    if path:
        from backend.services.files.managed_file_gateway import inspect_for_read
        try:
            inspect_for_read(file_result_service._to_local_host_path(path))
        except (ValueError, OSError, MapCoreConflict) as exc:
            return jsonify(final_data(409, str(exc), None)), 409
    return get_file_preview_impl(path)


def _workspace_root(value):
    from backend.services.mapcore.binding import is_marked

    root, _ = _project_tree_target(value)
    files = Path(FILES_DIR).resolve()
    raw = Path(_to_local_host_path(value)).expanduser().absolute()
    if (root == files or not _tree_path_allowed(raw, files) or
            (root.parent != files and not is_marked(root))):
        raise ValueError("Choose a project")
    return root


@files_bp.get('/api/files/workspace-search')
def get_workspace_search():
    from backend.services.files.workspace_search import search_workspace

    try:
        root = _workspace_root(request.args.get("project_path", ""))
        result = search_workspace(root, request.args.get("q", ""))
        response = jsonify(final_data(200, "ok", result))
        response.headers["Cache-Control"] = "private, no-store"
        return response
    except (MapCoreConflict, ValueError, OSError, RuntimeError):
        return jsonify(final_data(400, "Choose a project and search for 2–160 characters", None)), 400


@files_bp.get('/api/files/figure-index')
def get_figure_index():
    from backend.services.files.figure_index import figure_index
    import hashlib

    project = request.args.get("project_path", "")
    try:
        root = _workspace_root(project)
        data = figure_index(root, request.args.get("path", ""))
        data["studio_project_id"] = hashlib.sha256(str(root).encode()).hexdigest()[:24]
        return jsonify(final_data(200, "ok", data))
    except (MapCoreConflict, ValueError, OSError):
        return jsonify(final_data(404, "Figure context is unavailable for this project", None)), 404


@files_bp.route('/api/files/docx-preview', methods=['GET'])
def serve_docx_preview():
    _sync_file_result_service_config()
    return serve_docx_preview_impl(request.args.get('path'))


@files_bp.route('/api/files/output-bundle', methods=['GET'])
def get_output_bundle():
    """List the real files inside one task-scoped project output directory."""

    project_path = _to_local_host_path(str(request.args.get("project_path") or "").strip())
    root_path = str(request.args.get("root_path") or "").strip()
    if not project_path or not root_path:
        return jsonify(final_data(400, "project_path and root_path are required", None)), 400
    try:
        payload = build_output_bundle(
            project_path=project_path,
            root_path=root_path,
            files_root=FILES_DIR,
            action_id=str(request.args.get('action_id') or ''),
            run_id=str(request.args.get('run_id') or ''),
        )
    except FileNotFoundError as exc:
        return jsonify(final_data(404, str(exc), None)), 404
    except ValueError as exc:
        return jsonify(final_data(400, str(exc), None)), 400
    return jsonify(final_data(200, "ok", payload)), 200





@files_bp.route('/api/files', methods=['GET'])
def traverse_directory_route():
    if request.args.get("view") == "projects":
        # The workspace picker only needs immediate project folders. In particular,
        # don't enumerate every result, run archive and hidden working directory.
        with os.scandir(FILES_DIR) as entries:
            tree = [
                {"name": item.name, "path": item.path.replace("\\", "/"), "isFile": False}
                for item in entries
                if not item.name.startswith((".", "__")) and item.is_dir(follow_symlinks=False)
            ]
        tree.sort(key=lambda item: item["name"].casefold())
        tree = with_project_collections(tree, FILES_DIR)
    else:
        tree = traverse_directory(FILES_DIR)
    data = {"files": tree}
    if request.args.get('view') == 'projects':
        data['windows_folder_picker'] = windows_folders.available()
    return jsonify(final_data(200, "ok", data)), 200


@files_bp.post('/api/files/windows-folder')
def select_windows_folder():
    try:
        return jsonify(final_data(202, 'Choose a folder in Windows', windows_folders.begin(request))), 202
    except PermissionError as exc:
        return jsonify(final_data(403, str(exc), None)), 403
    except (OSError, ValueError) as exc:
        return jsonify(final_data(409, str(exc), None)), 409


@files_bp.get('/api/files/windows-folder/<token>')
def windows_folder_result(token):
    try:
        result = windows_folders.result(token, FILES_DIR)
        response = jsonify(final_data(200, 'ok', result))
        response.headers['Cache-Control'] = 'no-store'
        return response
    except (OSError, ValueError) as exc:
        return jsonify(final_data(409, str(exc), None)), 409


@files_bp.get('/api/files/children')
def list_file_children():
    """File Manager: one directory only. Never probe for grandchildren."""
    root = Path(FILES_DIR).absolute()
    try:
        raw = request.args.get("path", "").replace("\\", "/")
        target = root / raw
        if "\0" in raw or ".." in target.parts or not target.is_relative_to(root):
            raise ValueError
        # Check each component, including links pointing back into the workspace.
        current = root
        for name in target.relative_to(root).parts:
            current /= name
            if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
                raise ValueError
        if target.resolve(strict=True) != root.resolve(strict=True) / target.relative_to(root):
            raise ValueError
        parts = target.relative_to(root).parts
        linked = bool(parts) and windows_folders.linked(root / parts[0])
        rows = []
        with os.scandir(target) as entries:
            for item in entries:
                directory = item.is_dir(follow_symlinks=False)
                if not directory and not item.is_file(follow_symlinks=False):
                    continue
                if directory and hasattr(item, "is_junction") and item.is_junction():
                    continue
                row = {"name": item.name, "path": item.path.replace("\\", "/"),
                       "isFile": not directory, "dirList": []}
                if not parts and directory and windows_folders.linked(item.path):
                    row['windows_link'] = True
                if linked and (parts[1] if len(parts) > 1 else item.name).casefold() in {'raw', '.windows-input'}:
                    row['read_only'] = True
                rows.append(row)
    except (ValueError, RuntimeError):
        return jsonify(final_data(400, "Invalid folder path", None)), 400
    except (FileNotFoundError, NotADirectoryError):
        return jsonify(final_data(404, "Folder not found. Refresh its parent.", None)), 404
    except PermissionError:
        return jsonify(final_data(403, "Cannot read this folder", None)), 403
    except OSError:
        return jsonify(final_data(500, "Unable to list this folder", None)), 500
    rows.sort(key=lambda row: (row["isFile"], row["name"].casefold()))
    if target == root:
        rows = with_project_collections(rows, root)
    return jsonify(final_data(200, "ok", {"workDir": root.as_posix(), "files": rows})), 200


def _project_tree_target(project_path: str, relative_path: str = "", *, allow_file=False) -> tuple[Path, Path]:
    files_root = Path(FILES_DIR).expanduser().resolve()
    project_root = Path(_to_local_host_path(project_path)).expanduser().resolve()
    try:
        project_root.relative_to(files_root)
    except ValueError as exc:
        raise ValueError("project_path must be inside the files workspace") from exc
    if not project_root.exists() or not project_root.is_dir():
        raise FileNotFoundError("Project folder not found")

    relative_text = str(relative_path or "").replace("\\", "/").strip("/")
    relative_parts = [part for part in relative_text.split("/") if part]
    if any(part in {".", ".."} for part in relative_parts):
        raise ValueError("Invalid relative_path")
    target = project_root.joinpath(*relative_parts).resolve()
    try:
        target.relative_to(project_root)
    except ValueError as exc:
        raise ValueError("relative_path escapes the project folder") from exc
    if not target.exists() or not (target.is_dir() or allow_file and target.is_file()):
        raise FileNotFoundError("Project directory not found")
    return project_root, target


def _tree_path_allowed(path: Path, parent: Path) -> bool:
    try:
        parts = path.relative_to(parent).parts
    except ValueError:
        return False
    for name in parts:
        parent /= name
        if (name.startswith(".") or name.lower() in {"__pycache__", "node_modules"}
                or parent.is_symlink() or (hasattr(parent, "is_junction") and parent.is_junction())):
            return False
    return True


def _list_project_entries(root: Path, target: Path, *, compact: bool):
    """List a single level. A folder's expander is a hint, not a probe of its contents."""
    rows = []
    prefix = target.relative_to(root).as_posix()
    prefix = "" if prefix == "." else prefix + "/"
    with os.scandir(target) as children:
        for item in children:
            if (item.name.startswith(".") or item.name.lower() in {"__pycache__", "node_modules"}
                    or "\\" in item.name):
                continue
            try:
                directory = item.is_dir(follow_symlinks=False)
                if directory and hasattr(item, "is_junction") and item.is_junction():
                    continue
                if not directory and not item.is_file(follow_symlinks=False):
                    continue
                row = {"name": item.name, "relative_path": prefix + item.name,
                       "is_file": not directory, "has_children": directory}
                if not compact:
                    meta = item.stat(follow_symlinks=False)
                    row.update(size_bytes=None if directory else meta.st_size, modified_at=meta.st_mtime)
                rows.append(row)
            except FileNotFoundError:
                # A task published or moved this entry between readdir and stat.
                continue
    rows.sort(key=lambda row: (row["is_file"], row["name"].casefold(), row["name"]))
    return rows


@files_bp.route('/api/files/project-tree', methods=['GET'])
def get_project_tree():
    """List one level of the current Project workspace for the floating file tree."""

    project_path = str(request.args.get("project_path") or "").strip()
    relative_path = str(request.args.get("relative_path") or "").strip()
    if not project_path:
        return jsonify(final_data(400, "project_path is required", None)), 400
    try:
        entry_mode = request.args.get('entry') == '1'
        project_root, target = _project_tree_target(project_path, relative_path, allow_file=entry_mode)
        # The normal floating tree and declared task inputs have the same boundary.
        raw_project = Path(_to_local_host_path(project_path)).absolute()
        raw_target = project_root / relative_path.replace('\\', '/').strip('/')
        if (not _tree_path_allowed(raw_project, Path(FILES_DIR).absolute())
                or not _tree_path_allowed(raw_target, project_root)):
            raise ValueError('This path is not available in the project file browser')
        if entry_mode and target.is_file():
            return jsonify(final_data(200, 'ok', {
                'project_path': project_path, 'relative_path': target.relative_to(project_root).as_posix(),
                'is_file': True, 'name': target.name, 'size_bytes': target.stat().st_size,
            })), 200
        if request.args.get('verify') == '1':
            from backend.services.mapcore.binding import resolve
            from backend.services.files.mapcore_watch import enqueue
            bound = resolve(project_root)
            if bound:
                relative = target.relative_to(project_root).as_posix()
                enqueue(bound, None if relative == '.' else [relative], origin='explicit_access')
        entries = _list_project_entries(project_root, target, compact=request.args.get('compact') == '1')
    except FileNotFoundError as exc:
        return jsonify(final_data(404, str(exc), None)), 404
    except (OSError, ValueError) as exc:
        return jsonify(final_data(400, str(exc), None)), 400

    normalized_relative = target.relative_to(project_root).as_posix()
    if normalized_relative == ".":
        normalized_relative = ""
    return jsonify(
        final_data(
            200,
            "ok",
            {
                "project_path": project_path,
                "relative_path": normalized_relative,
                "is_file": False,
                "entries": entries,
                "truncated": False,
            },
        )
    ), 200


@files_bp.route('/api/files/project-tree-revision', methods=['GET'])
def get_project_tree_revision():
    """Cheap SQL notification version; never enumerates project files."""
    from backend.services.mapcore.binding import resolve
    try:
        path = _to_local_host_path(str(request.args.get('project_path') or ''))
        if not path or not Path(path).absolute().is_relative_to(Path(FILES_DIR).absolute()):
            raise ValueError('Select a project inside the files workspace')
        bound = resolve(path)
        return jsonify(final_data(200, 'ok', {'revision': bound.store.project(bound.project_id)['head_seq'] if bound else None})), 200
    except (ValueError, OSError, MapCoreConflict) as exc:
        return jsonify(final_data(409, str(exc), None)), 409


@files_bp.route('/api/files/project-attachments', methods=['POST'])
def upload_project_chat_attachment():
    """Store one Project Chat attachment in project_data/media."""

    project_path = str(request.form.get("project_path") or "").strip()
    uploaded = request.files.get("file")
    if not project_path or uploaded is None:
        return jsonify(final_data(400, "project_path and file are required", None)), 400
    try:
        project_root, _target = _project_tree_target(project_path)
        attachment = save_project_attachment(
            project_path=str(project_root),
            file_storage=uploaded,
        )
    except FileNotFoundError as exc:
        return jsonify(final_data(404, str(exc), None)), 404
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        return jsonify(final_data(400, str(exc), None)), 400
    return jsonify(final_data(200, "Attachment uploaded", {"attachment": attachment})), 200


@files_bp.route('/api/files/project-attachments/content', methods=['GET'])
def serve_project_chat_attachment():
    """Serve one validated Project attachment for chat preview/download."""

    project_path = str(request.args.get("project_path") or "").strip()
    relative_path = str(request.args.get("path") or "").strip()
    if not project_path or not relative_path:
        return jsonify(final_data(400, "project_path and path are required", None)), 400
    try:
        project_root, _target = _project_tree_target(project_path)
        attachment_path = resolve_project_attachment_file(
            project_path=str(project_root),
            relative_path=relative_path,
        )
    except FileNotFoundError as exc:
        return jsonify(final_data(404, str(exc), None)), 404
    except (OSError, ValueError) as exc:
        return jsonify(final_data(400, str(exc), None)), 400
    return send_file(attachment_path, as_attachment=False, download_name=attachment_path.name)


# 妞ゅ爼鍎?imports
@files_bp.route('/api/files/upload', methods=['POST'])
def upload_file():
    # 1. 濡偓閺屻儴顕Ч鍌欒厬閺勵垰鎯侀張澶嬫瀮娴?
    if 'file' not in request.files:
        return jsonify(final_data(400, 'No file part', None)), 400

    file = request.files['file']
    # 閸撳秶顏导鐘虫降閻ㄥ嫮娲伴弽鍥熅瀵?(娓氬顩?"./files" 閹?"/mnt/f/...")
    path = request.form.get('path')

    if not path:
        path = FILES_DIR

    # 2. 绾喖鐣鹃悧鈺冩倞鐎涙ê鍋嶇捄顖氱窞
    # 婵″倹鐏夐弰顖滅卜鐎电鐭惧?(婵?/mnt/f/...) 閻╁瓨甯撮悽顭掔礉閸氾箑鍨幏鍏煎复妞ゅ湱娲伴弽鍦窗瑜?
    if os.path.isabs(path) or _is_windows_abs_path(path):
        save_dir = _to_local_host_path(path)
    else:
        save_dir = os.path.join(BASE_DIR, path)

    # 绾喕绻氶弬鍥︽婢剁懓鐡ㄩ崷?
    # 鐎瑰鍙忛懢宄板絿閺傚洣娆㈤崥?
    filename = secure_filename(file.filename)
    # 閺堚偓缂佸牏娈戦悧鈺冩倞缂佹繂顕捄顖氱窞
    storage_path = os.path.join(save_dir, filename)

    # Save/overwrite is a human command, not another Chat approval. A marked
    # project MUST NOT fall back to file.save if File Service is unavailable.
    from backend.services.files.managed_file_gateway import save as managed_save
    from backend.services.mapcore.store import MapCoreConflict
    try:
        windows_folders.guard_file_path(storage_path)
        receipt = managed_save(storage_path, file.stream, expected_sha=request.form.get('expected_sha256'))
        if receipt is not None:
            return jsonify(final_data(200, 'Saved through File Service; prior content retained',
                                      {'path': storage_path, 'file_operation': receipt})), 200
    except (ValueError, OSError, MapCoreConflict) as exc:
        return jsonify(final_data(409, str(exc), None)), 409

    # 3. 娣囨繂鐡ㄩ弬鍥︽閸掓壆鈥栭惄?
    try:
        os.makedirs(save_dir, exist_ok=True)
        file.save(storage_path)
        log_info(f"[Upload] File saved to disk: {storage_path}")
    except Exception as e:
        return jsonify(final_data(500, f"Disk write error: {str(e)}", None)), 500

    # 4. 閸愭瑥鍙?MySQL 閺佺増宓佹惔?
    try:
        # 閸忓牊顥呴弻銉︽殶閹诡喖绨遍柌灞炬Ц娑撳秵妲稿鑼病閺堝绻栨稉顏呮瀮娴犳湹绨?(闂冨弶顒涢柌宥咁槻閹绘帒鍙嗛幎銉╂晩)
        existing_file, _ = get_file_record_by_path(storage_path)

        if existing_file:
            existing_file = upsert_file_record(storage_path)
            log_info(f"[Upload] Existing registry row updated: file_id={existing_file.get('id')}")

            _trigger_project_map_refresh(save_dir, source="Upload")

            return jsonify(final_data(200, "ok", {"path": storage_path, "file_id": existing_file.get("id")})), 200
        else:
            # 婵″倹鐏夋稉宥呯摠閸︻煉绱濋崚娑樼紦閺傛媽顔囪ぐ?
            # 鐠侊紕鐣?Hash (婵″倹鐏夐弬鍥︽婢额亜銇囧楦款唴鐠哄疇绻冮敍宀勬Щ濮濄垹宕辨い?
            file_hash = "skipped_for_speed"
            if os.path.getsize(storage_path) < MAX_FAST_HASH_BYTES:  # Skip hashing huge files.
                file_hash = calculate_file_hash(storage_path)

            new_file = upsert_file_record(
                storage_path,
                sha256=file_hash,
                mime_type=file.content_type or 'application/octet-stream',
            )
            log_info(f"[Upload] New registry row inserted: file_id={new_file.get('id')}")

            _trigger_project_map_refresh(save_dir, source="Upload")

            return jsonify(final_data(200, "ok", {"path": storage_path, "file_id": new_file.get("id")})), 200

    except Exception as e:
        log_error(f"[Upload] Registry error: {e}")
        return jsonify(final_data(500, f"Registry error: {str(e)}", None)), 500


@files_bp.route('/api/files/watch-events', methods=['POST'])
def receive_host_file_events():
    """Authenticated notification-only bridge. The host cannot submit facts or writes."""
    import hmac
    from sqlalchemy import select
    from backend.services.mapcore import schema as db
    from backend.services.mapcore.binding import resolve
    from backend.services.mapcore.store import configured_store
    from backend.services.files.mapcore_watch import enqueue, validate_hint
    secret_path = Path(BASE_DIR) / 'instance' / 'file-watch-token'
    if not secret_path.is_file() or not hmac.compare_digest(
        secret_path.read_text().strip(), request.headers.get('X-File-Watch-Token', '')
    ):
        return jsonify(final_data(403, 'File watcher authentication required', None)), 403
    data = request.get_json(silent=True) or {}
    changed = data.get('paths')
    if changed is not None and (not isinstance(changed, list) or len(changed) > 256):
        return jsonify(final_data(400, 'Invalid change notification batch', None)), 400
    try:
        for value in changed or []:
            validate_hint(value)
        store = configured_store()
        with store.read_snapshot() as conn:
            roots = list(conn.execute(select(db.projects.c.source_path).where(db.projects.c.authority == 'mapcore')).scalars())
        for root in roots:
            project = Path(root)
            if not project.is_relative_to(Path(FILES_DIR)):
                continue
            selected = []
            for value in changed or []:
                target = Path(FILES_DIR) / str(value)
                if '..' in target.parts or target.is_absolute() and not target.is_relative_to(Path(FILES_DIR)):
                    raise ValueError('Invalid notification path')
                if target.is_relative_to(project):
                    relative = target.relative_to(project).as_posix()
                    if relative == '.':
                        selected = None
                        break
                    validate_hint(relative)
                    selected.append(relative)
            if changed is None or selected is None or selected:
                enqueue(resolve(root), None if changed is None or selected is None else selected, origin='windows_host')
        return jsonify(final_data(200, 'Notifications queued for verification', None)), 200
    except (ValueError, OSError) as exc:
        return jsonify(final_data(409, str(exc), None)), 409


@files_bp.route('/api/files/rename', methods=['POST'])
def rename_file_entry():
    from backend.services.files.managed_file_gateway import locate
    from backend.services.mapcore.events import Actor
    from backend.services.mapcore.store import MapCoreConflict
    from backend.services.files.mapcore_task_files import propose_task_change
    import uuid
    data = request.get_json(silent=True) or {}
    name = str(data.get('name') or '').strip()
    if not name or name in {'.', '..'} or any(c in name for c in '/\\\0'):
        return jsonify(final_data(400, 'Enter one valid file or folder name', None)), 400
    try:
        target = _to_local_host_path(str(data.get('path') or ''))
        windows_folders.guard_file_path(target)
        found = locate(target)
        if not found:
            raise ValueError('Managed rename requires a MapCore project')
        bound, source = found
        destination = (Path(source).parent / name).as_posix()
        files, actor = bound.files(), Actor('human', 'user')
        with bound.store.read_snapshot() as conn:
            task = next((r for r in files._rows(conn, 'task') if r['payload'].get('task_root_dir') == source), None)
        if task:
            current = bound.tasks().current(task['entity_id'])[1]
            preview = propose_task_change(files, action_id=task['entity_id'], operation='move', actor=actor,
                                          expected_version=current['version'], request_id=uuid.uuid4().hex, destination=destination)
        else:
            preview = files.propose(actor=actor, request_id=uuid.uuid4().hex, operation='move', path=source, destination=destination)
        files.approve(preview['operation_id'], actor=actor, expected_revision=preview['revision'], plan_hash=preview['plan_hash'])
        receipt = files.execute(preview['operation_id'])
        return jsonify(final_data(200, 'Renamed; file references updated', {'path': str(Path(bound.project_path) / destination), 'file_operation': receipt})), 200
    except (ValueError, OSError, MapCoreConflict) as exc:
        return jsonify(final_data(409, str(exc), None)), 409



@files_bp.route('/api/files/save_meta', methods=['POST'])
@files_bp.route('/api/files/save_notes', methods=['POST'])
def save_meta_manually():
    data = request.get_json()
    path = data.get('path')
    notes_text = data.get('notes')
    if notes_text is None:
        notes_text = data.get('metaText')

    if not path or notes_text is None:
         return jsonify(final_data(400, 'Path and notes are required', None)), 400

    file_record, project_path = get_file_record_by_path(path)

    if not file_record:
        return jsonify(final_data(404, 'File record not found in registry', None)), 404

    try:
        new_notes = save_file_notes(
            project_path=project_path,
            file_id=int(file_record.get("id") or 0),
            payload_char=notes_text,
        )

        return jsonify(final_data(200, "Save successful", {"notes_id": new_notes.get("id")})), 200

    except Exception as e:
        log_error(f"[SaveNotes] Registry error: {e}")
        return jsonify(final_data(500, str(e), None)), 500


@files_bp.route('/api/files/save_fig_notes', methods=['POST'])
def save_fig_notes_manually():
    data = request.get_json() or {}
    path = data.get('path')
    fig_notes_text = data.get('figNotesMarkdown')
    if fig_notes_text is None:
        fig_notes_text = data.get('figNotes')

    if not path or fig_notes_text is None:
        return jsonify(final_data(400, 'Path and figNotesMarkdown are required', None)), 400

    try:
        local_path = _to_local_host_path(str(path))
        working_dir = os.path.dirname(local_path) if os.path.isfile(local_path) else local_path
        artifact = public_artifact_payload(
            save_fig_notes_for_path(
                local_path,
                fig_notes_markdown=str(fig_notes_text or ""),
                working_dir=working_dir,
                chat_id="file_manager",
            )
        )
        if not artifact:
            return jsonify(final_data(404, 'Image artifact not found or could not be created', None)), 404
        return jsonify(final_data(200, "Save successful", {"artifact": artifact})), 200
    except Exception as e:
        log_error(f"[SaveFigNotes] Artifact error: {e}")
        return jsonify(final_data(500, str(e), None)), 500



@files_bp.route('/api/files/newFolder', methods=['POST'])
def create_new_folder():
    data = request.get_json(silent=True) or {}
    parent_path = str(data.get('path') or '').strip()
    folder_name = str(data.get('newDirName') or '').strip()

    if not parent_path:
        return jsonify(final_data(400, 'path parameter is required', None)), 400
    if not folder_name:
        return jsonify(final_data(400, 'newDirName parameter is required', None)), 400
    if folder_name in {'.', '..'} or any(sep in folder_name for sep in ('/', '\\')) or chr(0) in folder_name:
        return jsonify(final_data(400, 'Invalid folder name', None)), 400

    try:
        local_parent = _to_local_host_path(parent_path)
        parent_abs = os.path.abspath(local_parent).replace("\\", "/")
        target_abs = os.path.abspath(os.path.join(parent_abs, folder_name)).replace("\\", "/")

        if target_abs != parent_abs and not target_abs.startswith(parent_abs.rstrip('/') + '/'):
            return jsonify(final_data(400, 'Invalid folder path', None)), 400
        if os.path.exists(target_abs):
            return jsonify(final_data(409, 'Folder already exists', {'path': target_abs})), 409

        windows_folders.guard_file_path(target_abs)
        from backend.services.files.managed_file_gateway import mkdir
        receipt = mkdir(target_abs)
        if receipt is not None:
            return jsonify(final_data(200, 'Folder created through File Service', {'path': target_abs, 'file_operation': receipt})), 200
        os.makedirs(target_abs, exist_ok=False)
        _trigger_project_map_refresh(parent_abs, source="NewFolder")
        return jsonify(final_data(200, "ok", {"path": target_abs})), 200
    except ValueError as exc:
        return jsonify(final_data(409, str(exc), None)), 409
    except Exception as e:
        return jsonify(final_data(500, str(e), None)), 500


# [娣囶喗鏁奸悧鍦?鐢附婀佺紒鐔活吀鏉堟挸鍤惃鍕殶閹诡喖绨卞〒鍛倞閸戣姤鏆?
def delete_db_records_by_path(target_path):
    """
    閺嶈宓佺捄顖氱窞闁帒缍婇崚鐘绘珟閺佺増宓佹惔鎾茶厬閻ㄥ嫭澧嶉張澶屾祲閸忓疇顔囪ぐ鏇礉楠炶泛婀幒褍鍩楅崣鎷岀翻閸戣櫣绮虹拋鈥蹭繆閹垬鈧?
    """
    try:
        deleted = delete_records_by_path(target_path)
        if not deleted:
            log_info(f"[Registry Cleanup] No registry records found for path: {target_path}")
            return 0
        log_info("\n" + "="*40)
        log_info("REGISTRY CLEANUP REPORT")
        log_info(f"Target Path: {target_path}")
        log_info("----------------------------------------")
        log_info(f"Files deleted:    {deleted}")
        log_info("="*40 + "\n")
        return deleted

    except Exception as e:
        log_error(f"[DB Cleanup] Failed to delete records: {e}")
        raise e
@files_bp.route('/api/files/delete', methods=['POST'])
def delete_directory():
    data = request.get_json()
    path = data.get('path')

    if not path:
        return jsonify(final_data(400, 'path parameter is required', None)), 400

    try:
        # A. 閸忓牊澧界悰灞炬殶閹诡喖绨卞〒鍛倞 (閸︺劎澧块悶鍡楀灩闂勩倕澧犻敍灞间簰娓氬潡鈧俺绻冪捄顖氱窞閹垫儳鍩岀拋鏉跨秿)
        # 鏉╂瑩鍣峰楦款唴閸忓牐娴嗘稉铏圭卜鐎电鐭惧鍕簰绾喕绻氶崠褰掑帳缁墽鈥?
        local_path = _to_local_host_path(path)
        abs_path = os.path.abspath(local_path).replace("\\", "/")
        try:
            windows_folders.guard_file_path(abs_path)
        except ValueError as exc:
            return jsonify(final_data(403, str(exc), None)), 403
        if _is_biolab_control_path(abs_path):
            log_warning(f"[Files] Refused to delete BioLab control path: {abs_path}")
            return jsonify(final_data(403, "Refusing to delete BioLab control state (.biolab) from FileManager. Use BioLab → Reset project state instead.", {"path": path})), 403

        from backend.services.files.managed_file_gateway import change
        receipt = change(local_path, operation='trash')
        if receipt is not None:
            return jsonify(final_data(200, 'Moved to trash; restore from File history',
                                      {'path': path, 'recoverable': True, 'file_operation': receipt})), 200
        # Registered task folders use the same recoverable lifecycle in Files.
        from backend.services.files import task_bundle_service as bundles
        from backend.services.biolab.worker import worker_execution_session_service as task_sessions
        target = Path(local_path).resolve()
        for project_root in (target, *target.parents):
            if not (project_root / ".biolab").is_dir():
                continue
            for state in bundles.states(str(project_root)):
                if state.get("deleted"):
                    continue
                task_root = bundles.safe_path(str(project_root), state["root_dir"])
                if task_root == target:
                    action = task_sessions.get_execution_action(str(project_root), state["session_id"], state["action_id"])
                    bundles.delete_task(str(project_root), state["action_id"], int(action["version"]))
                    from backend.routes.worker_routes import _project_execution_action_to_plan
                    _project_execution_action_to_plan(str(project_root), task_sessions.get_execution_session(str(project_root), state["session_id"]))
                    return jsonify(final_data(200, "Task and folder moved to recoverable recycle bin", {"path": path, "recoverable": True})), 200
                if task_root.is_relative_to(target):
                    return jsonify(final_data(409, "This folder contains registered tasks; delete the tasks individually first", None)), 409
                if target.is_relative_to(task_root):
                    return jsonify(final_data(409, "Use Project Files → File change history to preview and recycle task results; direct deletion is disabled", None)), 409
            if target.is_relative_to(project_root / 'outputs'):
                return jsonify(final_data(409, "Use Project Files → File change history for recoverable output deletion", None)), 409

        delete_db_records_by_path(abs_path)

        # B. 閸愬秵澧界悰宀€澧块悶鍡楀灩闂?
        delete_recursive(local_path)

        return jsonify(final_data(200, "Deletion successful and database cleaned", {"path": path})), 200
    except Exception as e:
        return jsonify(final_data(500, str(e), None)), 500

@files_bp.route('/api/files/workDir', methods=['GET'])
def get_fault_file_path():
    return jsonify(final_data(200,"ok" ,{'workDir': FILES_DIR})), 200

# 15閺囧瓨鏁奸悽銊﹀煕閻ㄥ嫰绮拋銈呬紣娴ｆ粏鐭惧?
@files_bp.route('/api/files/workDir', methods=['POST'])
def update_default_file_path():
    data = request.get_json()
    username = 'user1'
    new_path = data.get('path')

    # 濡偓閺屻儲妲搁崥锔藉絹娓氭稐绨￠悽銊﹀煕閸氬秴鎷伴弬鎷岀熅瀵?
    if not username or not new_path:
        return jsonify(final_data(400,'Username and new path are required',None)), 400

    # 閺囧瓨鏌婇悽銊﹀煕姒涙顓荤捄顖氱窞
    rows_affected = update_default_path_by_username(username, new_path)

    if rows_affected >= 0:
        return jsonify(final_data(200,"ok",None)), 200
    else:
        return jsonify(final_data(404, 'User not found or update failed',None)), 404

# 濡剝瀚欓崝鐔诲厴閿涘矁绻戦崶鐐扮娑擃亜娲栫粵?
