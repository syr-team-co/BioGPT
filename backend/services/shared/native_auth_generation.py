"""Non-secret auth epochs shared by backend/runner native process caches.

Official CLIs still exclusively own login credentials. These markers contain
only a random generation, schema and timestamp; an absent generation is read
as zero without creating directories or touching any authentication files.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import time
import uuid


def _location(kind, home):
    from . import native_model_session as sessions
    if kind not in {"claude_code", "codex"}:
        raise ValueError("Unsupported native authentication kind")
    # Resolving only the directory name normalizes aliases across processes;
    # no authentication file is opened, parsed, or even enumerated.
    key = sessions.digest([kind, str(Path(home).resolve())])
    root = sessions.ROOT / ".auth-generations"
    if root.is_symlink() or root.resolve() != root.absolute():
        raise ValueError("Native auth generation directory cannot use symlinked paths")
    target = root / (key + ".json")
    if target.is_symlink():
        raise ValueError("Native auth generation marker cannot be a symlink")
    return key, root, target


def read_generation(kind, home):
    _, _, target = _location(kind, home)
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "0"
    except (OSError, ValueError) as exc:
        raise RuntimeError("Native auth generation metadata is unavailable") from exc
    generation = data.get("generation") if isinstance(data, dict) else None
    if not isinstance(generation, str) or len(generation) != 32 or any(char not in "0123456789abcdef" for char in generation):
        raise RuntimeError("Native auth generation metadata is invalid")
    return generation


def bump_generation(kind, home):
    from .native_model_session import session_lock
    key, root, target = _location(kind, home)
    # Native conversation stripes are hexadecimal; this distinct, very short
    # authentication operation cannot deadlock a held conversation lock.
    with session_lock("auth-" + key):
        _, root, target = _location(kind, home)
        root.mkdir(parents=True, exist_ok=True, mode=0o700)
        generation = uuid.uuid4().hex
        value = {"schema": "biogpt.native-auth-generation.v1", "generation": generation, "updated_at": time.time()}
        temporary = root / (target.stem + ".tmp-" + uuid.uuid4().hex)
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump(value, handle, ensure_ascii=True)
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        return generation
