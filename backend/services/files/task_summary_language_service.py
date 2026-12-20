"""Reviewed, project-local English display copies of historical task summaries.

Never writes task records, audit events, plans, or scientific artifacts. Translation
is prepared offline once, not by a model in a request or polling loop.
"""
from __future__ import annotations

from functools import lru_cache
import hashlib
import json
from pathlib import Path

from backend.services.biolab.workspace.workspace_paths import biolab_dir

SUMMARY_FIELDS = frozenset({
    'summary', 'execution_summary', 'result_summary', 'direct_answer', 'answer',
    'task_answer', 'completed_work_summary', 'remaining_work_summary',
    'completion_label', 'verdict_label', 'key_observations', 'limitations',
    'next_action', 'next_step', 'interruption_message', 'cancellation_reason',
    'cancel_reason', 'stop_reason', 'reason',
})
PRESERVE_FIELDS = frozenset({
    'messages', 'chat_history', 'history_messages', 'tool_calls', 'events',
    'staged_notebook', 'notebook', 'code', 'content', 'stdout', 'stderr',
    'prompt', 'system_prompt', 'context', 'plan', 'confirmed_plan', 'plan_history',
    'draft', 'proposal', 'project_map', 'specialist_project_maps',
    'input_refs', 'output_refs', 'inputs', 'outputs', 'output_files',
    'expected_outputs', 'completion_criteria', 'specialist_plan', 'reference_code',
    'resolved_input_manifest', 'change_assessment', 'evidence',
})
CATALOG_RELATIVE_PATH = 'localization/task_summaries.en.json'


def text_id(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def catalog_path(project_path: str) -> Path | None:
    control = biolab_dir(project_path)
    if not control:
        return None
    root = Path(control)
    path = root / CATALOG_RELATIVE_PATH
    if root.is_symlink() or path.parent.is_symlink() or path.is_symlink():
        return None
    return path


@lru_cache(maxsize=32)
def _read_catalog(path: str, signature: tuple[int, int]) -> dict[str, str]:
    del signature  # The signature is the cache invalidation key.
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
        if data.get('schema_version') != 1 or data.get('language') != 'en':
            return {}
        result = {}
        for row in data.get('entries', []):
            source, translated = row.get('source'), row.get('english')
            if (isinstance(source, str) and isinstance(translated, str)
                    and translated.strip() and row.get('id') == text_id(source)):
                result[source] = translated
        return result
    except (OSError, ValueError, AttributeError, TypeError):
        return {}


def transform_summaries(value, translate, *, field: str = ''):
    """Copy only narrative summary fields; never touch logs or executable plans."""
    if isinstance(value, dict):
        return {key: (item if key in PRESERVE_FIELDS else
                      transform_summaries(item, translate, field=key))
                for key, item in value.items()}
    if isinstance(value, list):
        return [transform_summaries(item, translate, field=field) for item in value]
    if isinstance(value, str) and field in SUMMARY_FIELDS:
        return translate(value)
    return value


def _translations(project_path: str) -> dict[str, str]:
    path = catalog_path(project_path)
    try:
        stat = path.stat() if path else None
    except OSError:
        return {}
    if not stat:
        return {}
    return _read_catalog(str(path), (stat.st_mtime_ns, stat.st_size))


def english_task_summaries(project_path: str, payload):
    translations = _translations(project_path)
    if not translations:
        return payload
    return transform_summaries(payload, lambda source: translations.get(source, source))


def install_task_summary_display(app):
    """Localize task API responses only, after all domain work has completed."""
    from flask import request

    @app.after_request
    def display_historical_task_summaries(response):
        relevant = request.blueprint in {'project_flow', 'task_bundles', 'file_tasks', 'observer'}
        relevant = relevant or request.path.startswith('/api/worker/execution-session')
        relevant = relevant or request.path == '/api/projects/workspace'
        if (not relevant or '/events' in request.path or response.is_streamed
                or not response.is_json or response.status_code != 200
                or response.headers.get('Content-Encoding', 'identity') != 'identity'):
            return response
        data = request.get_json(silent=True) if request.method != 'GET' else request.args
        data = data if hasattr(data, 'get') else {}
        project = data.get('project_path') or data.get('current_folder') or data.get('folder')
        if not project:
            return response
        # Use the existing File Service boundary; do not read arbitrary catalogs
        # from a path supplied to an unrelated or rejected API request.
        from backend.routes.file_routes import _project_tree_target
        try:
            project = str(_project_tree_target(str(project))[0])
        except (ValueError, OSError):
            return response
        # Avoid parsing large task responses again when no catalog exists.
        translations = _translations(project)
        if not translations:
            return response
        original = response.get_json()
        translated = transform_summaries(original, lambda source: translations.get(source, source))
        if translated != original:
            response.set_data(app.json.dumps(translated))
        return response
