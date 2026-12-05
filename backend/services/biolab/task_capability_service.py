from __future__ import annotations

import hashlib
import json
import re
import shlex
import time
from typing import Any

from backend.services.biolab.worker.container_runtime_service import ContainerManager
from backend.services.biolab.worker.worker_registry_service import (
    get_worker_record,
    list_package_profiles,
    list_worker_local_skills,
)
from backend.services.biolab.worker.worker_runtime_service import WorkerRuntime

CAPABILITY_PREFLIGHT_SCHEMA_VERSION = 1
_AUTO_INSTALLABLE_PACKAGE_RE = re.compile(
    r"^[A-Za-z][A-Za-z0-9._-]{0,127}(?:\[[A-Za-z0-9_,.-]+\])?$"
)


def _clean_text(value: Any, *, limit: int = 300) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def _as_bool(value: Any, *, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y", "on"}


def _normalize_package_name(value: str) -> str:
    clean = _clean_text(value).lower()
    for separator in ("===", "==", ">=", "<=", "~=", "!=", ">", "<"):
        if separator in clean:
            clean = clean.split(separator, 1)[0].strip()
            break
    if "[" in clean:
        clean = clean.split("[", 1)[0].strip()
    return clean


def _package_auto_installable(requirement: dict[str, Any]) -> bool:
    """Allow only ordinary registry package names in automatic task setup."""
    name = _clean_text(requirement.get("name"), limit=200)
    language = str(requirement.get("language") or "python").strip().lower()
    if language not in {"python", "r"}:
        return False
    if not name or not _AUTO_INSTALLABLE_PACKAGE_RE.fullmatch(name):
        return False
    lowered = name.casefold()
    return not any(
        marker in lowered
        for marker in ("http://", "https://", "git+", "ssh://", "file:", "../", "\\")
    )


def _version_tuple(value: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", str(value or ""))
    return tuple(int(item) for item in numbers[:4])


def _version_satisfies(available: str, requirement: str) -> bool:
    required = _clean_text(requirement, limit=80)
    if not required or required.casefold() in {"any", "*", "any version", "任意"}:
        return True
    operator = ">="
    for candidate in (">=", "<=", "==", ">", "<"):
        if required.startswith(candidate):
            operator = candidate
            required = required[len(candidate) :].strip()
            break
    available_tuple = _version_tuple(available)
    required_tuple = _version_tuple(required)
    if not available_tuple or not required_tuple:
        return False
    width = max(len(available_tuple), len(required_tuple))
    left = available_tuple + (0,) * (width - len(available_tuple))
    right = required_tuple + (0,) * (width - len(required_tuple))
    return {
        ">=": left >= right,
        "<=": left <= right,
        "==": left == right,
        ">": left > right,
        "<": left < right,
    }[operator]


def _normalize_requirement(item: Any, *, kind: str) -> dict[str, Any] | None:
    if isinstance(item, str):
        payload: dict[str, Any] = {"name": item}
    elif isinstance(item, dict):
        payload = dict(item)
    else:
        return None
    name = _clean_text(payload.get("name") or payload.get("id") or payload.get("package") or payload.get("tool"))
    if not name:
        return None
    requirement = {
        "name": name,
        "required": _as_bool(payload.get("required"), default=True),
        "reason": _clean_text(payload.get("reason"), limit=500),
    }
    if kind == "package":
        language = _clean_text(payload.get("language") or payload.get("type") or "python").lower()
        requirement["language"] = "r" if language in {"r", "bioconductor", "bioc"} else "python"
        requirement["version"] = _clean_text(payload.get("version") or payload.get("min_version"), limit=80)
    return requirement


def normalize_capability_requirements(value: Any, *, kind: str) -> list[dict[str, Any]]:
    rows = value if isinstance(value, list) else []
    result: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for item in rows:
        normalized = _normalize_requirement(item, kind=kind)
        if not normalized:
            continue
        language = str(normalized.get("language") or "")
        key = (str(normalized["name"]).casefold(), language)
        if key in seen:
            continue
        seen.add(key)
        result.append(normalized)
        if len(result) >= 30:
            break
    return result


def _capability_requirement_signature(
    worker_id: int,
    package_requirements: list[dict[str, Any]],
    skill_requirements: list[dict[str, Any]],
    tool_requirements: list[dict[str, Any]],
) -> str:
    payload = {
        "worker_id": int(worker_id or 0),
        "required_packages": package_requirements,
        "required_skills": skill_requirements,
        "required_tools": tool_requirements,
    }
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _runtime_identity(state: dict[str, Any] | None) -> dict[str, str]:
    payload = state if isinstance(state, dict) else {}
    return {
        key: _clean_text(payload.get(key), limit=500)
        for key in ("container_id", "image_id", "container_name")
        if _clean_text(payload.get(key), limit=500)
    }


def can_reuse_runtime_capability_preflight(card: dict[str, Any], *, worker_id: int) -> bool:
    """Reuse a successful runtime check while the concrete worker runtime is unchanged."""

    safe_worker_id = int(worker_id or 0)
    preflight = card.get("capability_preflight") if isinstance(card.get("capability_preflight"), dict) else {}
    if (
        safe_worker_id <= 0
        or preflight.get("check_mode") != "runtime"
        or preflight.get("status") != "ready"
        or bool(preflight.get("blocking"))
        or list(preflight.get("missing_required") or [])
        or list(preflight.get("unknown") or [])
        or int(preflight.get("target_worker_id") or 0) != safe_worker_id
    ):
        return False

    package_requirements = normalize_capability_requirements(card.get("required_packages"), kind="package")
    skill_requirements = normalize_capability_requirements(card.get("required_skills"), kind="skill")
    tool_requirements = normalize_capability_requirements(card.get("required_tools"), kind="tool")
    expected_signature = _capability_requirement_signature(
        safe_worker_id,
        package_requirements,
        skill_requirements,
        tool_requirements,
    )
    if str(preflight.get("requirement_signature") or "").strip() != expected_signature:
        return False

    checked_identity = _runtime_identity(preflight.get("runtime_identity"))
    if not checked_identity:
        return False
    current_state = WorkerRuntime.load_state(safe_worker_id, allow_stale=True)
    current_identity = _runtime_identity(current_state)
    if not current_identity:
        return False
    return all(current_identity.get(key) == value for key, value in checked_identity.items())


def _recorded_packages(worker_id: int) -> dict[tuple[str, str], Any]:
    try:
        rows = list_package_profiles(worker_db_id=worker_id, limit=500)
    except Exception:
        rows = []
    records: dict[tuple[str, str], Any] = {}
    for row in rows:
        name = _normalize_package_name(getattr(row, "package_name", ""))
        pkg_type = _clean_text(getattr(row, "package_type", "python")).lower()
        language = "r" if pkg_type in {"r", "bioconductor", "bioc"} else "python"
        if name:
            records[(name, language)] = row
    return records


def _active_skills(worker_id: int) -> dict[str, dict[str, Any]]:
    try:
        rows = list_worker_local_skills(worker_id)
    except Exception:
        rows = []
    records: dict[str, dict[str, Any]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        binding = row.get("binding") if isinstance(row.get("binding"), dict) else {}
        if not bool(row.get("enabled", True)) or not bool(row.get("visible_to_worker", True)):
            continue
        if binding and not bool(binding.get("active", True)):
            continue
        for value in (row.get("id"), row.get("display_name")):
            key = _clean_text(value).casefold()
            if key:
                records[key] = row
    return records


def _tool_result(requirement: dict[str, Any], tools: dict[str, Any]) -> dict[str, Any]:
    name = str(requirement["name"])
    matched = next(
        (value for key, value in tools.items() if str(key).casefold() == name.casefold()),
        None,
    )
    result = {**requirement, "kind": "tool", "status": "unknown", "available_version": ""}
    if isinstance(matched, dict):
        result["status"] = "found" if bool(matched.get("available")) else "missing"
        result["path"] = _clean_text(matched.get("path"), limit=500)
        result["available_version"] = _clean_text(matched.get("version"), limit=200)
    return result


def _package_runtime_result(
    requirement: dict[str, Any],
    *,
    container: Any,
    tools: dict[str, Any],
) -> dict[str, Any]:
    name = str(requirement["name"])
    language = str(requirement.get("language") or "python")
    result = {
        **requirement,
        "kind": "package",
        "status": "unknown",
        "available_version": "",
        "auto_installable": _package_auto_installable(requirement),
    }
    if language == "r":
        tool = next(
            (value for key, value in tools.items() if str(key).casefold() == "rscript"),
            None,
        )
        rscript = _clean_text(tool.get("path"), limit=500) if isinstance(tool, dict) and tool.get("available") else ""
        if not rscript:
            return result
        safe_name = name.replace("'", "\\'")
        command = (
            f"{shlex.quote(rscript)} -e \"if (!requireNamespace('{safe_name}', quietly=TRUE)) quit(status=9); "
            f"cat(as.character(packageVersion('{safe_name}')))\""
        )
    else:
        tool = next(
            (value for key, value in tools.items() if str(key).casefold() in {"python3", "python"} and isinstance(value, dict) and value.get("available")),
            None,
        )
        python_path = _clean_text(tool.get("path"), limit=500) if isinstance(tool, dict) else ""
        if not python_path:
            return result
        distribution = _normalize_package_name(name)
        code = (
            "import importlib.metadata as m; "
            f"print(m.version({distribution!r}))"
        )
        command = f"{shlex.quote(python_path)} -c {shlex.quote(code)}"
    exit_code, output = ContainerManager.exec_command(container, command)
    result["status"] = "found" if exit_code == 0 else "missing"
    if exit_code == 0:
        result["available_version"] = _clean_text(str(output or "").splitlines()[-1] if output else "", limit=100)
        if not _version_satisfies(result["available_version"], str(requirement.get("version") or "")):
            result["status"] = "missing"
            result["version_mismatch"] = True
    return result


def _recommendations(results: list[dict[str, Any]], *, worker_bound: bool) -> list[str]:
    auto_packages = [
        row["name"]
        for row in results
        if row.get("kind") == "package"
        and row.get("status") == "missing"
        and bool(row.get("required", True))
        and bool(row.get("auto_installable"))
    ]
    missing_packages = [
        row["name"]
        for row in results
        if row.get("kind") == "package"
        and row.get("status") == "missing"
        and row["name"] not in auto_packages
    ]
    missing_skills = [row["name"] for row in results if row.get("kind") == "skill" and row.get("status") == "missing"]
    missing_tools = [row["name"] for row in results if row.get("kind") == "tool" and row.get("status") == "missing"]
    unknown = [row["name"] for row in results if row.get("status") == "unknown"]
    rows: list[str] = []
    if not worker_bound:
        rows.append("Assign a project Specialist to this task, then refresh the capability check.")
    if auto_packages:
        rows.append("These packages will be installed and checked again before the task runs: " + ", ".join(auto_packages) + ".")
    if missing_packages:
        rows.append("Install the missing packages through Manage Specialist: " + ", ".join(missing_packages) + ".")
    if missing_skills:
        rows.append("Add or enable the required Skills for the target Specialist: " + ", ".join(missing_skills) + ". Alternatively, assign a Specialist that has these Skills.")
    if missing_tools:
        rows.append("Replace or update the Specialist runtime to provide: " + ", ".join(missing_tools) + ".")
    if unknown:
        rows.append("These capabilities have not been verified against the actual runtime. Refresh the check before confirming the task: " + ", ".join(unknown) + ".")
    return rows


def preflight_task_card_capabilities(
    project_path: str,
    card: dict[str, Any],
    *,
    force_runtime: bool = False,
    specialist_instance_id: str | None = None,
) -> dict[str, Any]:
    target = card.get("target_worker") if isinstance(card.get("target_worker"), dict) else {}
    try:
        worker_id = int(target.get("worker_id") or 0)
    except Exception:
        worker_id = 0
    package_requirements = normalize_capability_requirements(card.get("required_packages"), kind="package")
    skill_requirements = normalize_capability_requirements(card.get("required_skills"), kind="skill")
    tool_requirements = normalize_capability_requirements(card.get("required_tools"), kind="tool")
    requirement_signature = _capability_requirement_signature(
        worker_id,
        package_requirements,
        skill_requirements,
        tool_requirements,
    )
    recorded_packages = _recorded_packages(worker_id) if worker_id > 0 else {}
    skills = _active_skills(worker_id) if worker_id > 0 else {}
    results: list[dict[str, Any]] = []

    runtime_state: dict[str, Any] = {}
    container = None
    runtime_error = ""
    if worker_id > 0:
        worker = get_worker_record(worker_id)
        try:
            if force_runtime:
                container = WorkerRuntime.start_container(
                    worker_id,
                    worker=worker,
                    host_work_dir=project_path,
                    specialist_instance_id=(str(specialist_instance_id or "").strip() or None),
                    project_path=project_path,
                )
                if container is None:
                    runtime_error = ContainerManager.last_worker_start_error()
                else:
                    inspect_tools = [row["name"] for row in tool_requirements]
                    if package_requirements:
                        inspect_tools.extend(["python3", "python", "Rscript"])
                    runtime_state = WorkerRuntime.inspect(
                        worker_id,
                        container=container,
                        worker=worker,
                        host_work_dir=project_path,
                        force=True,
                        tools=inspect_tools,
                    )
            else:
                runtime_state = WorkerRuntime.load_state(worker_id, allow_stale=True) or {}
        except Exception as exc:  # noqa: BLE001
            runtime_error = _clean_text(exc, limit=800)
    tools = runtime_state.get("tools") if isinstance(runtime_state.get("tools"), dict) else {}

    for requirement in package_requirements:
        if force_runtime and container is not None:
            result = _package_runtime_result(requirement, container=container, tools=tools)
        else:
            record = recorded_packages.get((_normalize_package_name(requirement["name"]), str(requirement.get("language") or "python")))
            result = {
                **requirement,
                "kind": "package",
                "status": "found" if record is not None else "unknown",
                "available_version": _clean_text(getattr(record, "version_installed", ""), limit=100) if record is not None else "",
                "source": "package_profile" if record is not None else "unverified",
                "auto_installable": _package_auto_installable(requirement),
            }
            if record is not None and not _version_satisfies(
                result["available_version"],
                str(requirement.get("version") or ""),
            ):
                result["status"] = "missing"
                result["version_mismatch"] = True
        results.append(result)

    for requirement in skill_requirements:
        matched = skills.get(str(requirement["name"]).casefold())
        results.append(
            {
                **requirement,
                "kind": "skill",
                "status": "found" if matched is not None else ("missing" if worker_id > 0 else "unknown"),
                "matched_skill_id": _clean_text(matched.get("id"), limit=120) if isinstance(matched, dict) else "",
                "available_version": "",
            }
        )

    for requirement in tool_requirements:
        results.append(_tool_result(requirement, tools) if worker_id > 0 else {**requirement, "kind": "tool", "status": "unknown", "available_version": ""})

    required_missing = [row for row in results if bool(row.get("required", True)) and row.get("status") == "missing"]
    auto_installable_missing = [
        row
        for row in required_missing
        if row.get("kind") == "package" and bool(row.get("auto_installable"))
    ]
    blocking_missing = [row for row in required_missing if row not in auto_installable_missing]
    unknown = [row for row in results if row.get("status") == "unknown"]
    any_missing = any(row.get("status") == "missing" for row in results)
    if required_missing and not blocking_missing and len(auto_installable_missing) == len(required_missing):
        status = "ready_after_install"
    elif required_missing:
        status = "missing"
    elif unknown:
        status = "unknown"
    elif any_missing:
        status = "missing"
    else:
        status = "ready"
    preflight = {
        "schema_version": CAPABILITY_PREFLIGHT_SCHEMA_VERSION,
        "status": status,
        "blocking": bool(blocking_missing),
        "checked_at": int(time.time() * 1000),
        "check_mode": "runtime" if force_runtime else "inventory",
        "target_worker_id": worker_id,
        "target_worker_name": _clean_text(target.get("worker_name"), limit=160),
        "target_specialist_instance_id": str(specialist_instance_id or "").strip() or None,
        "results": results,
        "missing_required": [f"{row['kind']}:{row['name']}" for row in required_missing],
        "blocking_required": [f"{row['kind']}:{row['name']}" for row in blocking_missing],
        "auto_install_packages": [
            {
                "name": row["name"],
                "language": row.get("language") or "python",
                "version": row.get("version") or "",
                "reason": row.get("reason") or "Task capability requirement",
            }
            for row in auto_installable_missing
        ],
        "unknown": [f"{row['kind']}:{row['name']}" for row in unknown],
        "recommendations": _recommendations(results, worker_bound=worker_id > 0),
        "runtime_error": runtime_error,
        "requirement_signature": requirement_signature,
        "runtime_identity": _runtime_identity(runtime_state),
    }
    card["required_packages"] = package_requirements
    card["required_skills"] = skill_requirements
    card["required_tools"] = tool_requirements
    card["capability_preflight"] = preflight
    return preflight


def capability_preflight_block_message(preflight: dict[str, Any]) -> str:
    missing = [
        str(item)
        for item in (preflight.get("blocking_required") or preflight.get("missing_required") or [])
        if str(item).strip()
    ]
    detail = ", ".join(missing) if missing else "required capabilities"
    recommendation = next(
        (str(item).strip() for item in preflight.get("recommendations") or [] if str(item).strip()),
        "Provide the missing capabilities or choose another Specialist first.",
    )
    return f"Capability preflight blocked confirmation. Missing: {detail}. {recommendation}"


def build_worker_capability_inventory(worker_id: int) -> dict[str, Any]:
    safe_worker_id = int(worker_id or 0)
    try:
        worker = get_worker_record(safe_worker_id) if safe_worker_id > 0 else None
    except Exception:
        worker = None
    package_rows = _recorded_packages(safe_worker_id) if safe_worker_id > 0 else {}
    try:
        skill_rows = list_worker_local_skills(safe_worker_id) if safe_worker_id > 0 else []
    except Exception:
        skill_rows = []
    try:
        runtime_state = WorkerRuntime.load_state(safe_worker_id, allow_stale=True) if safe_worker_id > 0 else None
    except Exception:
        runtime_state = None
    tools = runtime_state.get("tools") if isinstance(runtime_state, dict) and isinstance(runtime_state.get("tools"), dict) else {}
    packages = []
    for (name, language), row in package_rows.items():
        packages.append(
            {
                "name": name,
                "language": language,
                "version": _clean_text(getattr(row, "version_installed", ""), limit=100),
                "source": _clean_text(getattr(row, "source", ""), limit=100),
            }
        )
    skills = []
    for row in skill_rows:
        if not isinstance(row, dict):
            continue
        binding = row.get("binding") if isinstance(row.get("binding"), dict) else {}
        skills.append(
            {
                "id": _clean_text(row.get("id"), limit=120),
                "display_name": _clean_text(row.get("display_name"), limit=180),
                "enabled": bool(row.get("enabled", True)),
                "visible_to_worker": bool(row.get("visible_to_worker", True)),
                "binding_active": bool(binding.get("active", True)) if binding else True,
            }
        )
    return {
        "worker_id": safe_worker_id,
        "worker_name": _clean_text(
            worker.get("worker_name") if isinstance(worker, dict) else getattr(worker, "worker_name", ""),
            limit=180,
        ),
        "worker_type": _clean_text(
            worker.get("worker_type") if isinstance(worker, dict) else getattr(worker, "worker_type", ""),
            limit=180,
        ),
        "packages": sorted(packages, key=lambda row: (row["language"], row["name"]))[:200],
        "skills": [row for row in skills if row["id"]][:100],
        "tools": {
            str(name): {
                "available": bool(info.get("available")),
                "version": _clean_text(info.get("version"), limit=160),
            }
            for name, info in tools.items()
            if isinstance(info, dict)
        },
        "runtime_checked_at": runtime_state.get("checked_at") if isinstance(runtime_state, dict) else None,
    }
