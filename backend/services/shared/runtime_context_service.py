from __future__ import annotations

import sys
from typing import Any


def _candidate_modules() -> list[Any]:
    mods: list[Any] = []
    for name in ("__main__", "app"):
        mod = sys.modules.get(name)
        if mod is not None:
            mods.append(mod)
    return mods


def _get_backend_db():
    try:
        from backend.extensions import db as backend_db
    except Exception:
        return None
    return backend_db


def _get_legacy_worker_models():
    try:
        from backend.models import SavedWorkerModel, WorkerEnvModel
    except Exception:
        return None, None
    return SavedWorkerModel, WorkerEnvModel


def get_project_db_objects(base_dir_hint: str):
    for mod in _candidate_modules():
        if not hasattr(mod, "db"):
            continue
        return mod.db, None, None, None, getattr(mod, "BASE_DIR", base_dir_hint)
    return _get_backend_db(), None, None, None, base_dir_hint


def get_worker_db_objects():
    saved_worker_model, worker_env_model = _get_legacy_worker_models()
    for mod in _candidate_modules():
        if not hasattr(mod, "db"):
            continue
        return (
            mod.db,
            getattr(mod, "SavedWorkerModel", saved_worker_model),
            getattr(mod, "WorkerEnvModel", worker_env_model),
            None,
            None,
            None,
        )
    return _get_backend_db(), saved_worker_model, worker_env_model, None, None, None
