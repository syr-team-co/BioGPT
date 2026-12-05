from __future__ import annotations

import contextlib
import json
import os
import posixpath
import re
import tempfile
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from backend.services.biolab.workspace.workspace_bundle_service import load_plan_json
from backend.services.biolab.workspace.workspace_paths import (
    biolab_dir,
    execution_sessions_dir_path,
)

OUTPUT_LAYOUT_VERSION = 1
STANDARD_OUTPUT_DIRECTORIES = ("plots", "tables", "scripts", "objects")
_TASK_NO_RE = re.compile(r"^T(?P<number>0*[1-9][0-9]*)$", re.IGNORECASE)
_OUTPUT_DIR_RE = re.compile(r"^T(?P<number>[1-9][0-9]*)_(?P<title>.+)$", re.IGNORECASE)
_INVALID_TITLE_CHARS_RE = re.compile(r"[\\/:*?\"<>|\x00-\x1f]+")
_SEQUENCE_FILE = "task_sequence.json"
_MANAGED_REPORT_MARKER = "<!-- managed-task-report -->"
_STAGING_DIRECTORY = ".staging"
_OUTPUT_HISTORY_DIRECTORY = "task_output_history"
_OUTPUT_TRASH_DIRECTORY = "task_output_trash"
_thread_lock = threading.RLock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            if os.path.exists(temporary):
                os.unlink(temporary)
        except OSError:
            pass


def _read_json_object(path: Path) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return dict(payload) if isinstance(payload, dict) else {}


@contextlib.contextmanager
def _sequence_lock(project_path: str) -> Iterator[None]:
    root_text = biolab_dir(project_path)
    if not root_text:
        raise ValueError("Invalid project path")
    root = Path(root_text)
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root / ".task-sequence.lock"
    with _thread_lock:
        with lock_path.open("a+", encoding="utf-8") as handle:
            try:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            except (ImportError, OSError):
                pass
            try:
                yield
            finally:
                try:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                except (ImportError, OSError):
                    pass


def normalize_task_no(value: Any) -> str:
    text = str(value or "").strip().upper()
    match = _TASK_NO_RE.fullmatch(text)
    if not match:
        return ""
    number = int(match.group("number"))
    return f"T{number:03d}"


def sanitize_task_title(value: Any, *, max_chars: int = 72) -> str:
    text = unicodedata.normalize("NFKC", str(value or "").strip())
    text = _INVALID_TITLE_CHARS_RE.sub("_", text)
    text = re.sub(r"\s+", "_", text)
    text = re.sub(r"_+", "_", text).strip(" ._")
    if not text:
        text = "Untitled task"
    text = text[: max(12, int(max_chars or 72))].rstrip(" ._") or "Untitled task"
    while len(text.encode("utf-8")) > 180:
        text = text[:-1].rstrip(" ._")
    return text or "Untitled task"


def task_output_dir(task_no: str, title: str) -> str:
    clean_task_no = normalize_task_no(task_no)
    if not clean_task_no:
        raise ValueError("A valid task number is required")
    return f"outputs/{clean_task_no}_{sanitize_task_title(title)}"


def task_staging_output_dir(action_id: str) -> str:
    clean_action_id = str(action_id or "").strip()
    if not re.fullmatch(r"act_[A-Za-z0-9_-]{4,96}", clean_action_id):
        raise ValueError("A valid Execution Action ID is required")
    return f"outputs/{_STAGING_DIRECTORY}/{clean_action_id}"


def _task_number(value: Any) -> int:
    clean = normalize_task_no(value)
    return int(clean[1:]) if clean else 0


def _scan_existing_task_numbers(project_path: str) -> set[int]:
    numbers: set[int] = set()
    try:
        plan = load_plan_json(project_path) or {}
    except Exception:
        plan = {}
    for node in list(plan.get("nodes") or []):
        if isinstance(node, dict):
            number = _task_number(node.get("task_no"))
            if number:
                numbers.add(number)

    session_root = Path(execution_sessions_dir_path(project_path))
    if session_root.is_dir():
        for session_file in session_root.glob("*/session.json"):
            payload = _read_json_object(session_file)
            action = payload.get("current_action")
            if isinstance(action, dict):
                number = _task_number(action.get("task_no"))
                if number:
                    numbers.add(number)

    outputs_root = Path(project_path).expanduser().resolve() / "outputs"
    if outputs_root.is_dir():
        for candidate in outputs_root.iterdir():
            if not candidate.is_dir():
                continue
            match = _OUTPUT_DIR_RE.fullmatch(candidate.name)
            if match:
                numbers.add(int(match.group("number")))
    return numbers


def _reusable_plan_task_no(project_path: str, *, title: str) -> str:
    try:
        plan = load_plan_json(project_path) or {}
    except Exception:
        plan = {}
    expected_title = str(title or "").strip().casefold()
    if not expected_title:
        return ""
    outputs_root = Path(project_path).expanduser().resolve() / "outputs"
    terminal_statuses = {
        "success",
        "succeeded",
        "completed",
        "done",
        "failed",
        "error",
        "cancelled",
        "blocked",
    }
    for node in list(plan.get("nodes") or []):
        if not isinstance(node, dict):
            continue
        node_title = str(
            node.get("title") or node.get("task_title") or node.get("label") or ""
        ).strip().casefold()
        status = str(node.get("status") or "").strip().lower()
        task_no = normalize_task_no(node.get("task_no"))
        if node_title != expected_title or status in terminal_statuses or not task_no:
            continue
        if outputs_root.is_dir() and any(
            candidate.is_dir() and candidate.name.startswith(f"{task_no}_")
            for candidate in outputs_root.iterdir()
        ):
            continue
        return task_no
    return ""


def allocate_task_output_layout(
    project_path: str,
    *,
    title: str,
    preferred_task_no: str = "",
) -> dict[str, Any]:
    """Allocate one durable user-facing task number and output directory."""

    with _sequence_lock(project_path):
        sequence_path = Path(biolab_dir(project_path)) / _SEQUENCE_FILE
        sequence = _read_json_object(sequence_path)
        used_numbers = _scan_existing_task_numbers(project_path)
        preferred = _task_number(
            preferred_task_no
            or _reusable_plan_task_no(project_path, title=title)
        )
        if preferred:
            number = preferred
        else:
            stored_next = max(1, int(sequence.get("next_number") or 1))
            number = max(stored_next, max(used_numbers, default=0) + 1)
        next_number = max(
            int(sequence.get("next_number") or 1),
            number + 1,
            max(used_numbers, default=0) + 1,
        )
        task_no = f"T{number:03d}"
        output_dir = task_output_dir(task_no, title)
        _atomic_write_json(
            sequence_path,
            {
                "schema_version": 1,
                "next_number": next_number,
                "last_allocated_task_no": task_no,
                "updated_at": _utc_now(),
            },
        )
        return {
            "layout_version": OUTPUT_LAYOUT_VERSION,
            "task_no": task_no,
            "output_dir": output_dir,
            "directories": list(STANDARD_OUTPUT_DIRECTORIES),
        }


def normalize_expected_outputs(
    values: list[Any] | tuple[Any, ...] | None,
    *,
    action_id: str,
    output_dir: str,
) -> list[str]:
    """Expand task-relative output contracts under the server-owned bundle root."""

    clean_root = str(output_dir or "").strip().replace("\\", "/").strip("/")
    clean_action_id = str(action_id or "").strip()
    rows: list[str] = []
    seen: set[str] = set()
    for raw in list(values or [])[:50]:
        text = str(raw or "").strip()
        if not text:
            continue
        normalized = text.replace("\\", "/").strip("`").strip()
        for placeholder in ("<output_dir>", "{output_dir}", "${output_dir}"):
            normalized = normalized.replace(placeholder, clean_root)
        for placeholder in ("<action_id>", "{action_id}", "${action_id}", "$ACTION_ID"):
            normalized = normalized.replace(placeholder, clean_action_id)
        legacy_prefix = f"outputs/{clean_action_id}/" if clean_action_id else ""
        if legacy_prefix and normalized.startswith(legacy_prefix):
            normalized = f"{clean_root}/{normalized[len(legacy_prefix):]}"
        elif normalized.startswith("outputs/"):
            if normalized != clean_root and not normalized.startswith(f"{clean_root}/"):
                normalized = f"{clean_root}/{normalized.removeprefix('outputs/')}"
        elif normalized == "report.md" or normalized.startswith(
            tuple(f"{name}/" for name in STANDARD_OUTPUT_DIRECTORIES)
        ):
            normalized = f"{clean_root}/{normalized}"
        elif re.fullmatch(r"[^/\s]+\.[A-Za-z0-9]{1,12}", normalized):
            normalized = f"{clean_root}/{normalized}"
        if normalized.startswith("outputs/"):
            collapsed = posixpath.normpath(normalized)
            if collapsed == "outputs" or not collapsed.startswith("outputs/") or ".." in Path(collapsed).parts:
                raise ValueError("Expected output path escapes the task output directory")
            normalized = collapsed
        if normalized not in seen:
            seen.add(normalized)
            rows.append(normalized)
    return rows


def _safe_output_root(project_path: str, output_dir: str) -> Path:
    project_root = Path(project_path).expanduser().resolve()
    clean = str(output_dir or "").strip().replace("\\", "/").strip("/")
    parts = Path(clean).parts
    if parts and parts[0].lower() != "outputs":
        from backend.services.files.task_bundle_service import safe_path, states
        target = safe_path(project_path, clean)
        if any(not state.get("deleted") and target.is_relative_to(safe_path(project_path, state["root_dir"])) for state in states(project_path)):
            return target
    if not parts or parts[0].lower() != "outputs" or any(part in {"", ".", ".."} for part in parts):
        raise ValueError("Task output directory must be inside project outputs")
    physical_outputs = (project_root / "outputs").resolve()
    try:
        physical_outputs.relative_to(project_root)
    except ValueError as exc:
        raise ValueError("Project outputs directory escapes the project root") from exc
    current = project_root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Task output directory cannot contain symbolic links")
    output_root = (project_root / Path(*parts)).resolve()
    output_root.relative_to(physical_outputs)
    return output_root


def _safe_internal_root(project_path: str, category: str) -> Path:
    project_root = Path(project_path).expanduser().resolve()
    if category not in {_OUTPUT_HISTORY_DIRECTORY, _OUTPUT_TRASH_DIRECTORY}:
        raise ValueError("Unsupported internal task output category")
    internal_root = Path(biolab_dir(project_path)).expanduser().resolve() / category
    internal_root.relative_to(project_root)
    current = project_root
    for part in internal_root.relative_to(project_root).parts:
        current = current / part
        if current.is_symlink():
            raise ValueError("Internal task output path cannot contain symbolic links")
    internal_root.mkdir(parents=True, exist_ok=True)
    return internal_root


def runtime_task_action(action: dict[str, Any]) -> dict[str, Any]:
    """Return an action view pointing writes at its private attempt directory."""

    runtime_output_dir = str(action.get("runtime_output_dir") or "").strip()
    if not runtime_output_dir:
        return dict(action)
    runtime_action = dict(action)
    runtime_action["output_dir"] = runtime_output_dir
    runtime_action["output_bundle"] = {
        "root_path": runtime_output_dir,
        "artifacts": [],
    }
    return runtime_action


def publish_task_output_attempt(
    project_path: str,
    *,
    action: dict[str, Any],
) -> dict[str, Any]:
    """Atomically publish a successful replacement while preserving prior results."""

    official_dir = str(action.get("output_dir") or "").strip()
    runtime_dir = str(action.get("runtime_output_dir") or "").strip()
    if not runtime_dir or runtime_dir == official_dir:
        return {
            "published": False,
            "output_dir": official_dir,
            "archived_output_dirs": [],
        }
    staging_root = _safe_output_root(project_path, runtime_dir)
    expected_staging_parent = _safe_output_root(
        project_path,
        f"outputs/{_STAGING_DIRECTORY}",
    )
    if staging_root.parent != expected_staging_parent:
        raise ValueError("Replacement attempts must use the managed staging directory")
    if not staging_root.is_dir():
        raise FileNotFoundError("Replacement staging output directory does not exist")

    official_root = _safe_output_root(project_path, official_dir)
    outputs_root = _safe_output_root(project_path, "outputs")
    task_no = normalize_task_no(action.get("task_no"))
    if not task_no:
        raise ValueError("Replacement action has no valid task number")
    candidates = sorted(
        candidate
        for candidate in outputs_root.iterdir()
        if candidate.is_dir()
        and not candidate.is_symlink()
        and candidate.name.startswith(f"{task_no}_")
        and candidate != staging_root
    )
    history_root = _safe_internal_root(project_path, _OUTPUT_HISTORY_DIRECTORY)
    attempt_id = str(action.get("action_id") or "attempt").strip()
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    archived: list[tuple[Path, Path]] = []
    try:
        for index, candidate in enumerate(candidates, start=1):
            archive_target = (
                history_root
                / task_no
                / f"{timestamp}_{attempt_id}_{index}_{candidate.name}"
            )
            archive_target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(candidate, archive_target)
            archived.append((candidate, archive_target))
        official_root.parent.mkdir(parents=True, exist_ok=True)
        os.replace(staging_root, official_root)
    except Exception:
        for original, archive_target in reversed(archived):
            if archive_target.exists() and not original.exists():
                os.replace(archive_target, original)
        raise
    project_root = Path(project_path).expanduser().resolve()
    return {
        "published": True,
        "output_dir": official_dir,
        "archived_output_dirs": [
            target.relative_to(project_root).as_posix()
            for _, target in archived
        ],
    }


def trash_task_outputs(
    project_path: str,
    *,
    task_no: str = "",
    output_dirs: list[str] | tuple[str, ...] | None = None,
    action_id: str = "",
) -> list[str]:
    """Move a logical task's visible output folders to a recoverable trash area."""

    if action_id:
        from backend.services.files import task_bundle_service as bundles
        state = bundles.read_task(project_path, action_id, refresh=False)
        if state:
            result = bundles.trash(project_path, action_id)
            return [result["trash_dir"]] if result.get("trash_dir") else []

    normalized_task_no = normalize_task_no(task_no)
    outputs_root = _safe_output_root(project_path, "outputs")
    candidates: dict[str, Path] = {}
    for raw in list(output_dirs or []):
        clean = str(raw or "").strip()
        if not clean:
            continue
        candidate = _safe_output_root(project_path, clean)
        if candidate.parent == outputs_root and candidate.name != _STAGING_DIRECTORY:
            candidates[str(candidate)] = candidate
    if normalized_task_no and outputs_root.is_dir():
        for candidate in outputs_root.iterdir():
            if (
                candidate.is_dir()
                and not candidate.is_symlink()
                and candidate.name.startswith(f"{normalized_task_no}_")
            ):
                candidates[str(candidate)] = candidate
    trash_root = _safe_internal_root(project_path, _OUTPUT_TRASH_DIRECTORY)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    owner = str(action_id or normalized_task_no or "task").strip()
    project_root = Path(project_path).expanduser().resolve()
    moved: list[str] = []
    for index, candidate in enumerate(sorted(candidates.values()), start=1):
        if not candidate.exists():
            continue
        target = trash_root / f"{timestamp}_{owner}_{index}_{candidate.name}"
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(candidate, target)
        moved.append(target.relative_to(project_root).as_posix())
    return moved


def prepare_task_output_layout(
    project_path: str,
    *,
    action: dict[str, Any],
) -> dict[str, Any]:
    """Create the confirmed task bundle and its server-managed manifest."""

    output_dir = str(
        action.get("output_dir")
        or (action.get("output_bundle") or {}).get("root_path")
        or ""
    ).strip()
    output_root = _safe_output_root(project_path, output_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    for dirname in STANDARD_OUTPUT_DIRECTORIES:
        (output_root / dirname).mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema_version": 1,
        "layout_version": int(action.get("output_layout_version") or OUTPUT_LAYOUT_VERSION),
        "execution_run_id": action.get("execution_run_id"),
        "plan_version": action.get("plan_version"),
        "task_root_dir": action.get("task_root_dir"),
        "action_id": str(action.get("action_id") or "").strip(),
        "task_no": normalize_task_no(action.get("task_no")),
        "title": str(action.get("title") or "").strip(),
        "output_dir": output_dir,
        "status": "prepared",
        "directories": list(STANDARD_OUTPUT_DIRECTORIES),
        "artifacts": [],
        "created_at": _utc_now(),
        "updated_at": _utc_now(),
    }
    manifest_path = output_root / "manifest.json"
    existing = _read_json_object(manifest_path)
    if existing.get("created_at"):
        manifest["created_at"] = existing["created_at"]
    _atomic_write_json(manifest_path, manifest)
    report_path = output_root / "report.md"
    if not report_path.exists():
        report_path.write_text(
            "\n".join(
                [
                    _MANAGED_REPORT_MARKER,
                    f"# {manifest['task_no']} · {manifest['title']}",
                    "",
                    "The task is confirmed and the Specialist is working. The task summary will be saved here when it finishes.",
                    "",
                ]
            ),
            encoding="utf-8",
        )
    return manifest


def finalize_task_report(
    project_path: str,
    *,
    action: dict[str, Any],
    status: str,
    summary: str,
) -> str:
    """Fill the managed report without overwriting a Specialist-authored report."""

    output_dir = str(
        action.get("output_dir")
        or (action.get("output_bundle") or {}).get("root_path")
        or ""
    ).strip()
    output_root = _safe_output_root(project_path, output_dir)
    output_root.mkdir(parents=True, exist_ok=True)
    report_path = output_root / "report.md"
    existing = ""
    try:
        existing = report_path.read_text(encoding="utf-8") if report_path.exists() else ""
    except OSError:
        existing = ""
    if existing.strip() and _MANAGED_REPORT_MARKER not in existing:
        return report_path.relative_to(Path(project_path).expanduser().resolve()).as_posix()
    clean_status = str(status or "completed").strip().lower()
    status_label = "Run succeeded" if clean_status == "completed" else "Run failed"
    task_no = normalize_task_no(action.get("task_no"))
    title = str(action.get("title") or "Task results").strip()
    body = str(summary or "").strip() or "The Specialist did not provide a displayable task summary."
    report_path.write_text(
        "\n".join(
            [
                _MANAGED_REPORT_MARKER,
                f"# {task_no} · {title}" if task_no else f"# {title}",
                "",
                f"**Status: {status_label}**",
                "",
                body,
                "",
            ]
        ),
        encoding="utf-8",
    )
    return report_path.relative_to(Path(project_path).expanduser().resolve()).as_posix()


def update_task_output_manifest(
    project_path: str,
    *,
    action: dict[str, Any],
    status: str,
    artifacts: list[str] | tuple[str, ...] | None,
) -> dict[str, Any]:
    output_dir = str(
        action.get("output_dir")
        or (action.get("output_bundle") or {}).get("root_path")
        or ""
    ).strip()
    output_root = _safe_output_root(project_path, output_dir)
    manifest_path = output_root / "manifest.json"
    manifest = _read_json_object(manifest_path)
    if not manifest:
        manifest = prepare_task_output_layout(project_path, action=action)
    manifest.update(
        {
            "layout_version": int(
                action.get("output_layout_version") or OUTPUT_LAYOUT_VERSION
            ),
            "action_id": str(action.get("action_id") or "").strip(),
            "task_no": normalize_task_no(action.get("task_no")),
            "title": str(action.get("title") or "").strip(),
            "output_dir": output_dir,
            "status": str(status or "completed").strip().lower(),
            "artifacts": sorted(
                {
                    str(item or "").strip().replace("\\", "/")
                    for item in list(artifacts or [])
                    if str(item or "").strip()
                    and not str(item or "").strip().replace("\\", "/").endswith("/manifest.json")
                }
            ),
            "updated_at": _utc_now(),
        }
    )
    _atomic_write_json(manifest_path, manifest)
    return manifest
