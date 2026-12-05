from __future__ import annotations

from typing import Any

from backend.services.biolab.worker.worker_registry_service import (
    RegistryPackageProfile,
)
from backend.services.biolab.worker.worker_registry_service import (
    export_worker_memory_bundle as export_worker_memory_bundle_registry,
)
from backend.services.biolab.worker.worker_registry_service import (
    import_worker_memory_bundle as import_worker_memory_bundle_registry,
)
from backend.services.biolab.worker.worker_registry_service import (
    list_package_profiles as list_package_profiles_registry,
)
from backend.services.biolab.worker.worker_registry_service import (
    upsert_package_profile as upsert_package_profile_registry,
)
from backend.services.shared.logging_service import get_logger, to_log_message

logger = get_logger(__name__)


def _norm_pkg_name(value: Any) -> str:
    return str(value or "").strip().lower()


def _norm_pkg_type(value: Any) -> str:
    lowered = str(value or "python").strip().lower()
    return lowered if lowered in {"python", "r"} else "python"


def upsert_package_profile(
    *,
    worker_db_id: int,
    package_name: str,
    package_type: str = "python",
    version: str | None = None,
    source: str = "install",
    notes: str | None = None,
    increment_count: bool = True,
    observed_install_count: int | None = None,
    auto_commit: bool = True,
) -> RegistryPackageProfile | None:
    del auto_commit
    pkg_name = _norm_pkg_name(package_name)
    pkg_type = _norm_pkg_type(package_type)
    if not pkg_name:
        return None
    try:
        return upsert_package_profile_registry(
            worker_db_id=worker_db_id,
            package_name=pkg_name,
            package_type=pkg_type,
            version=(str(version).strip() if version else None),
            source=source,
            notes=notes,
            increment_count=increment_count,
            observed_install_count=observed_install_count,
        )
    except Exception as e:
        log_warning("[WorkerProfile] upsert package failed:", e)
        return None


def record_installed_packages(
    *,
    worker_db_id: int,
    packages: list[dict[str, Any]],
    source: str = "install",
) -> int:
    count = 0
    for pkg in packages:
        pkg_name = _norm_pkg_name(pkg.get("name"))
        if not pkg_name:
            continue
        pkg_type = _norm_pkg_type(pkg.get("language") or pkg.get("type") or "python")
        version = pkg.get("version")
        row = upsert_package_profile(
            worker_db_id=worker_db_id,
            package_name=pkg_name,
            package_type=pkg_type,
            version=(str(version).strip() if version else None),
            source=source,
            auto_commit=False,
        )
        if row is not None:
            count += 1
    return count


def list_package_profiles(
    *,
    worker_db_id: int,
    limit: int = 100,
) -> list[RegistryPackageProfile]:
    return list_package_profiles_registry(
        worker_db_id=worker_db_id,
        limit=limit,
    )


def build_package_context_blocks(*, worker_db_id: int) -> tuple[str, str]:
    """Return prompt context for base-image packages and frequently used packages."""
    all_rows = list_package_profiles(worker_db_id=worker_db_id, limit=500)

    base_rows = sorted(
        [r for r in all_rows if str(r.source or "") == "base_image"],
        key=lambda r: r.package_name,
    )[:20]

    notable_rows = [r for r in all_rows if (r.install_count or 0) >= 2]
    notable_rows.sort(key=lambda r: (-(r.install_count or 0), r.package_name))
    notable_rows = notable_rows[:15]

    base_block = ""
    if base_rows:
        lines = [
            f"- {r.package_name}" + (f" v{r.version_installed}" if r.version_installed else "")
            for r in base_rows
        ]
        base_block = "[Pre-installed in Worker Image]:\n" + "\n".join(lines)

    notable_block = ""
    if notable_rows:
        lines = [
            f"- {r.package_name} ({r.package_type})"
            + (f" v{r.version_installed}" if r.version_installed else "")
            + (f" [used {r.install_count}x]" if (r.install_count or 0) >= 2 else "")
            for r in notable_rows
        ]
        notable_block = "[Packages This Worker Has Used Before]:\n" + "\n".join(lines)

    return base_block, notable_block


def export_worker_memory_bundle(
    *,
    worker_db_id: int,
    include_workspace_notes: bool = True,
    include_cards: bool | None = None,
) -> dict[str, Any]:
    # include_cards is a legacy alias retained for callers/tests; it no longer
    # refers to old experience cards.
    return export_worker_memory_bundle_registry(
        worker_db_id=worker_db_id,
        include_workspace_notes=include_workspace_notes,
        include_cards=include_cards,
    )


def import_worker_memory_bundle(
    *,
    worker_db_id: int,
    bundle: dict[str, Any] | None,
    source: str = "image_import",
) -> dict[str, int]:
    return import_worker_memory_bundle_registry(
        worker_db_id=worker_db_id,
        bundle=bundle,
        source=source,
    )
