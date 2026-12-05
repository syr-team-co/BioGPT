from __future__ import annotations

import glob
import os
import shutil
from pathlib import Path

from flask import Blueprint, jsonify, request

from app_config import CONFIG
from backend.services.biolab.workspace.workspace_bundle_service import delete_plan_json
from backend.services.biolab.workspace.workspace_paths import BIOLAB_DIR_NAME, runs_path
from backend.services.shared.codex_cli_service import (
    cancel_codex_cli_login,
    get_codex_cli_login_status,
    logout_codex_cli,
    start_codex_cli_login,
)
from backend.services.shared.network_proxy_service import test_proxy_connection
from backend.services.shared.openai_client_service import test_model_provider_connection
from backend.services.shared.update_service import get_update_info, get_update_status, start_update
from backend.services.shared.user_settings_service import (
    get_app_settings,
    get_model_provider_setting,
    resolve_provider_api_key,
    reset_app_settings,
    update_app_settings,
)
from util import final_data

system_bp = Blueprint("system", __name__)
PROJECT_ROOT = str(Path(__file__).resolve().parents[2])
FILES_ROOT = os.path.join(PROJECT_ROOT, "files")


@system_bp.route("/api/result/clear", methods=["POST"])
def clear_tables():
    def delete_files_in_directory(directory, file_extensions=None):
        if file_extensions is None:
            file_extensions = [".png", ".csv", ".xlsx", ".jpg"]

        deleted_files = []
        for ext in file_extensions:
            pattern = os.path.join(directory, "**", f"output_*{ext}")
            for file_path in glob.glob(pattern, recursive=True):
                os.remove(file_path)
                deleted_files.append(file_path)

        return deleted_files

    try:
        delete_files_in_directory(FILES_ROOT)
    except Exception:
        return jsonify(final_data(500, "Delete failed, please try again later", None)), 500

    return jsonify(final_data(200, "Delete completed", {})), 200


@system_bp.route("/api/biolab/reset", methods=["POST"])
def reset_session():
    report = {
        "containers": "Stopped",
        "plan_files_deleted": 0,
        "run_dirs_deleted": 0,
        "redis_status": "Unchanged",
        "errors": [],
    }

    try:
        try:
            from backend.services.biolab.worker.container_runtime_service import ContainerManager

            ContainerManager.stop_all_containers()
        except Exception as e:
            report["errors"].append(f"Container Stop Error: {e}")

        try:
            for root, dirs, files in os.walk(FILES_ROOT):
                if os.path.basename(root) != BIOLAB_DIR_NAME:
                    continue
                try:
                    if delete_plan_json(os.path.dirname(root)):
                        report["plan_files_deleted"] += 1
                except Exception as e:
                    report["errors"].append(f"Plan Delete Error: {e}")
                runs_dir = runs_path(os.path.dirname(root))
                if os.path.isdir(runs_dir):
                    try:
                        shutil.rmtree(runs_dir)
                        report["run_dirs_deleted"] += 1
                    except Exception as e:
                        report["errors"].append(f"Run Delete Error: {e}")
        except Exception as e:
            report["errors"].append(f"Bundle Reset Error: {e}")

        try:
            import redis

            redis_client = redis.Redis(
                host=CONFIG.redis_host,
                port=CONFIG.redis_port,
                db=CONFIG.redis_db,
            )
            db_size_before = redis_client.dbsize()
            redis_client.flushall()
            report["redis_status"] = f"Flushed (Cleared {db_size_before} keys)"
        except Exception as e:
            report["errors"].append(f"Redis Error: {e}")

    except Exception as e:
        return jsonify({"code": 500, "msg": f"Reset failed: {e}", "report": report}), 500

    msg = (
        f"Session Reset Complete. "
        f"Plans Deleted: {report['plan_files_deleted']}, "
        f"Redis: {report['redis_status']}"
    )
    return jsonify({"code": 200, "msg": msg, "report": report}), 200


@system_bp.route("/api/settings", methods=["GET"])
def get_settings():
    try:
        settings = get_app_settings()
        return jsonify(final_data(200, "Settings loaded", settings)), 200
    except Exception as e:
        return jsonify(final_data(500, f"Failed to load settings: {e}", None)), 500


@system_bp.route("/api/settings", methods=["PUT"])
def save_settings():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(final_data(400, "Invalid settings payload", None)), 400
    try:
        settings = update_app_settings(payload)
        return jsonify(final_data(200, "Settings updated", settings)), 200
    except ValueError as e:
        return jsonify(final_data(400, str(e), None)), 400
    except Exception as e:
        return jsonify(final_data(500, f"Failed to save settings: {e}", None)), 500


@system_bp.route("/api/settings/reset", methods=["POST"])
def reset_settings():
    try:
        settings = reset_app_settings()
        return jsonify(final_data(200, "Settings reset to defaults", settings)), 200
    except Exception as e:
        return jsonify(final_data(500, f"Failed to reset settings: {e}", None)), 500


@system_bp.route("/api/settings/network-proxy/test", methods=["POST"])
def test_network_proxy():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(final_data(400, "Invalid proxy payload", None)), 400
    try:
        result = test_proxy_connection(str(payload.get("proxy_url") or "").strip())
        return jsonify(final_data(200, "Proxy connection ok", result)), 200
    except ValueError as e:
        return jsonify(final_data(400, str(e), None)), 400
    except Exception as e:
        return jsonify(
            final_data(
                200,
                "Proxy connection failed",
                {"ok": False, "error": str(e)},
            )
        ), 200


@system_bp.route("/api/settings/model-providers/test", methods=["POST"])
def test_model_provider():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(final_data(200, "Invalid provider payload", {"ok": False, "error": "Invalid provider payload"})), 200
    provider = payload.get("provider")
    provider_id = str(payload.get("provider_id") or "").strip()
    if not isinstance(provider, dict):
        provider = get_model_provider_setting(provider_id) if provider_id else {}
    if not isinstance(provider, dict) or not provider:
        return jsonify(final_data(200, "Provider config is required", {"ok": False, "error": "Provider config is required"})), 200
    provider = dict(provider)
    if payload.get("api_key"):
        provider["api_key"] = str(payload["api_key"]).strip()
    api_key = resolve_provider_api_key(provider_id, provider)
    model = str(payload.get("model") or "").strip()
    try:
        result = test_model_provider_connection(provider, api_key_override=api_key, model=model,
                                               test_vision=payload.get("test_vision") is True)
        if not result.get("ok"):
            return jsonify(final_data(200, "Provider test failed", result)), 200
        return jsonify(final_data(200, "Provider connection ok", result)), 200
    except Exception as e:
        from backend.services.shared.model_provider_probe import safe_error
        error = safe_error(e, api_key)
        return jsonify(final_data(200, "Provider test failed", {"ok": False, "error": error})), 200


@system_bp.route("/api/settings/model-providers/catalog", methods=["GET"])
def model_provider_catalog():
    from backend.services.shared.model_provider_registry import catalog
    return jsonify(final_data(200, "Provider presets; adding credentials never changes the default model", catalog()))


def _model_library_response(operation):
    from backend.services.shared.model_library_service import ModelLibraryConflict
    try:
        return jsonify(final_data(200, 'Saved models updated', operation()))
    except ModelLibraryConflict as exc:
        return jsonify(final_data(409, str(exc), None)), 409
    except ValueError as exc:
        return jsonify(final_data(400, str(exc), None)), 400
    except Exception:
        return jsonify(final_data(500, 'Saved models could not be updated. Existing project results are unchanged.', None)), 500


@system_bp.get('/api/settings/models')
def saved_models():
    from backend.services.shared.model_library_service import list_models
    return _model_library_response(list_models)


@system_bp.post('/api/settings/models/verify-and-save')
def verify_and_save_model():
    from backend.services.shared.model_library_service import verify_and_save
    def save():
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            raise ValueError('Provide model and connection settings')
        return verify_and_save(payload)
    return _model_library_response(save)


@system_bp.post('/api/settings/models/<entry_id>/default')
def set_saved_model_default(entry_id):
    from backend.services.shared.model_library_service import set_default
    return _model_library_response(lambda: set_default(entry_id))


@system_bp.post('/api/settings/models/default-enabled')
def set_saved_model_enabled():
    from backend.services.shared.model_library_service import set_default_enabled
    payload = request.get_json(silent=True) or {}
    return _model_library_response(lambda: set_default_enabled(payload.get('enabled') if isinstance(payload, dict) else None))


@system_bp.delete('/api/settings/models/<entry_id>')
def remove_saved_model(entry_id):
    from backend.services.shared.model_library_service import remove_model
    return _model_library_response(lambda: remove_model(entry_id))


@system_bp.route("/api/settings/model-providers/models", methods=["POST"])
def discover_provider_models():
    from backend.services.shared.model_provider_probe import discover_models
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(final_data(400, "Invalid provider payload", None)), 400
    provider_id = str(payload.get("provider_id") or "").strip()
    provider = payload.get("provider")
    if not isinstance(provider, dict):
        provider = get_model_provider_setting(provider_id)
    if not provider:
        return jsonify(final_data(400, "Provider configuration is required", None)), 400
    provider = dict(provider)
    if payload.get("api_key"):
        provider["api_key"] = str(payload["api_key"]).strip()
    return jsonify(final_data(200, "Model catalog is not a capability verification",
        discover_models(provider, resolve_provider_api_key(provider_id, provider))))


@system_bp.route("/api/settings/model-providers/codex-oauth/models", methods=["GET"])
def codex_model_options():
    from backend.services.shared.openai_codex_oauth_service import codex_oauth_model_catalog
    provider = get_model_provider_setting(str(request.args.get("provider_id") or "").strip())
    if provider.get("provider_type") != "openai_codex_oauth":
        return jsonify(final_data(400, "Select a saved Codex OAuth provider first", None)), 400
    return jsonify(final_data(200, "Model suggestions; account access requires a test", codex_oauth_model_catalog(provider))), 200


@system_bp.route("/api/settings/model-providers/codex-oauth/login", methods=["POST"])
def start_codex_oauth_login():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(final_data(200, "Invalid provider payload", {"ok": False, "error": "Invalid provider payload"})), 200
    provider = payload.get("provider")
    provider_id = str(payload.get("provider_id") or "").strip()
    if not isinstance(provider, dict):
        provider = get_model_provider_setting(provider_id) if provider_id else {}
    if not isinstance(provider, dict) or not provider:
        return jsonify(final_data(200, "Provider config is required", {"ok": False, "error": "Provider config is required"})), 200
    provider = dict(provider)
    if str(provider.get("provider_type") or "").strip() != "openai_codex_oauth":
        return jsonify(final_data(200, "Provider is not Codex OAuth", {"ok": False, "error": "Provider is not Codex OAuth"})), 200
    provider["login_mode"] = "device"
    from backend.services.shared.model_library_service import invalidate_login
    invalidate_login(provider)
    result = start_codex_cli_login(provider)
    return jsonify(final_data(200, "Codex OAuth login started", result)), 200


@system_bp.route("/api/settings/model-providers/codex-oauth/login/<session_id>", methods=["GET"])
def codex_oauth_login_status(session_id: str):
    result = get_codex_cli_login_status(str(session_id or "").strip())
    return jsonify(final_data(200, "Codex OAuth login status loaded", result)), 200


@system_bp.route("/api/settings/model-providers/codex-oauth/login/<session_id>/cancel", methods=["POST"])
def cancel_codex_oauth_login(session_id: str):
    result = cancel_codex_cli_login(str(session_id or "").strip())
    return jsonify(final_data(200, "Codex OAuth login cancelled", result)), 200


@system_bp.route("/api/settings/model-providers/codex-oauth/logout", methods=["POST"])
def logout_codex_oauth():
    payload = request.get_json(silent=True) or {}
    if not isinstance(payload, dict):
        return jsonify(final_data(200, "Invalid provider payload", {"ok": False, "error": "Invalid provider payload"})), 200
    provider = payload.get("provider")
    provider_id = str(payload.get("provider_id") or "").strip()
    if not isinstance(provider, dict):
        provider = get_model_provider_setting(provider_id) if provider_id else {}
    if not isinstance(provider, dict) or not provider:
        return jsonify(final_data(200, "Provider config is required", {"ok": False, "error": "Provider config is required"})), 200
    provider = dict(provider)
    if str(provider.get("provider_type") or "").strip() != "openai_codex_oauth":
        return jsonify(final_data(200, "Provider is not Codex OAuth", {"ok": False, "error": "Provider is not Codex OAuth"})), 200
    from backend.services.shared.model_library_service import invalidate_login
    invalidate_login(provider)
    result = logout_codex_cli(provider)
    return jsonify(final_data(200, "Codex OAuth logged out", result)), 200


def _claude_code_provider(payload):
    if not isinstance(payload, dict):
        raise ValueError("Invalid provider payload")
    provider = payload.get("provider")
    if not isinstance(provider, dict):
        provider = get_model_provider_setting(str(payload.get("provider_id") or ""))
    if not provider or provider.get("provider_type") != "claude_code":
        raise ValueError("Select a Claude Code login provider")
    return provider


@system_bp.route("/api/settings/model-providers/claude-code/<operation>", methods=["POST"])
def claude_code_auth(operation):
    from backend.services.shared import claude_code_service as cli
    handlers = {"login": cli.start_login, "status": cli.auth_status, "logout": cli.logout}
    if operation not in handlers:
        return jsonify(final_data(404, "Unknown Claude Code authentication operation", None)), 404
    try:
        provider = _claude_code_provider(request.get_json(silent=True) or {})
        if operation in {'login', 'logout'}:
            from backend.services.shared.model_library_service import invalidate_login
            invalidate_login(provider)
        result = handlers[operation](provider)
        return jsonify(final_data(200, "Claude Code authentication status", result))
    except (ValueError, RuntimeError, OSError, TimeoutError) as exc:
        from backend.services.shared.model_provider_probe import safe_error
        return jsonify(final_data(200, "Claude Code authentication failed", {"ok": False, "state": "error", "error": safe_error(exc)}))


@system_bp.route("/api/settings/model-providers/claude-code/login/<session_id>", methods=["GET"])
def claude_code_login_status(session_id):
    from backend.services.shared.claude_code_service import login_status
    return jsonify(final_data(200, "Claude Code login status", login_status(session_id)))


@system_bp.route("/api/settings/model-providers/claude-code/login/<session_id>/<operation>", methods=["POST"])
def claude_code_login_control(session_id, operation):
    from backend.services.shared.claude_code_service import cancel_login, submit_login_code
    try:
        if operation == "cancel":
            result = cancel_login(session_id)
        elif operation == "code":
            payload = request.get_json(silent=True) or {}
            result = submit_login_code(session_id, payload.get("code") if isinstance(payload, dict) else "")
        else:
            return jsonify(final_data(404, "Unknown login operation", None)), 404
        return jsonify(final_data(200, "Claude Code login updated", result))
    except (ValueError, OSError) as exc:
        return jsonify(final_data(200, "Claude Code login failed", {"ok": False, "error": str(exc)}))


@system_bp.route("/api/system/update/check", methods=["GET"])
def check_system_update():
    try:
        fetch = str(request.args.get("fetch", "1")).strip().lower() not in {"0", "false", "no"}
        return jsonify(final_data(200, "Update info loaded", get_update_info(fetch=fetch))), 200
    except Exception as e:
        return jsonify(final_data(500, f"Failed to check updates: {e}", None)), 500


@system_bp.route("/api/system/update/status", methods=["GET"])
def system_update_status():
    try:
        return jsonify(final_data(200, "Update status loaded", get_update_status())), 200
    except Exception as e:
        return jsonify(final_data(500, f"Failed to load update status: {e}", None)), 500


@system_bp.route("/api/system/update", methods=["POST"])
def run_system_update():
    try:
        return jsonify(final_data(200, "Update started", start_update())), 200
    except Exception as e:
        return jsonify(final_data(500, f"Failed to start update: {e}", None)), 500


@system_bp.route("/api/healthz", methods=["GET"])
def healthz():
    try:
        from backend.services.biolab.worker.worker_task_runner_service import (
            get_task_registry_summary,
        )

        task_runner = get_task_registry_summary()
    except Exception as exc:
        task_runner = {"runner_healthy": False, "error": str(exc)}
    payload = {
        "status": "ok",
        "app_env": str(CONFIG.app_env or "").strip() or "unknown",
        "redis_url": str(CONFIG.redis_url or "").strip(),
        "files_root": FILES_ROOT,
        "legacy_sqla_enabled": bool(str(os.environ.get("LEGACY_SQLA_ENABLED", "")).strip().lower() in {"1", "true", "yes", "on"}),
        "biolab_task_runner": task_runner,
    }
    return jsonify(final_data(200, "ok", payload)), 200


@system_bp.route("/test123", methods=["GET"])
def test123():
    response = ""
    return jsonify(final_data(200, "Delete completed", response)), 200
