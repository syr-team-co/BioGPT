from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
import uuid
from pathlib import Path
from typing import Any

from backend.services.biolab.worker import worker_registry_service
from backend.services.specialist.domain import SpecialistProfile, utc_now_iso

LEGACY_PROFILE_PREFIX = "sp_legacy_"
PROFILE_WORKSPACE_FILES = (
    "AGENTS.md",
    "SOUL.md",
    "TOOLS.md",
    "MEMORY.md",
    "USER.md",
    "IDENTITY.md",
    ".analysis_exp.md",
)
_PROFILE_WORKSPACE_PUBLISH_LOCK = threading.RLock()


def legacy_profile_id(worker_id: int) -> str:
    safe_worker_id = int(worker_id or 0)
    if safe_worker_id <= 0:
        raise ValueError("worker_id must be positive")
    return f"{LEGACY_PROFILE_PREFIX}{safe_worker_id}"


def legacy_worker_id_from_profile_id(profile_id: str) -> int | None:
    value = str(profile_id or "").strip().lower()
    if not value.startswith(LEGACY_PROFILE_PREFIX):
        return None
    try:
        worker_id = int(value[len(LEGACY_PROFILE_PREFIX):])
    except (TypeError, ValueError):
        return None
    return worker_id if worker_id > 0 else None


def _iso(value: Any) -> str | None:
    if value is None:
        return None
    isoformat = getattr(value, "isoformat", None)
    if callable(isoformat):
        return str(isoformat())
    return str(value).strip() or None


class SpecialistProfileRegistry:
    """Read-through Profile view over the canonical legacy Worker registry.

    Phase one intentionally avoids duplicating Worker data.  A deterministic
    Profile ID gives callers a stable Specialist identity while the existing
    registry remains the source of truth until an explicit migration happens.
    """

    def __init__(self, registry_module=worker_registry_service, *, project_root: str | None = None):
        self._registry = registry_module
        self._project_root = Path(project_root or registry_module.PROJECT_ROOT).resolve()

    @staticmethod
    def _from_worker(worker: Any) -> SpecialistProfile:
        worker_id = int(getattr(worker, "id", 0) or 0)
        if worker_id <= 0:
            raise ValueError("Legacy Worker has no valid ID")
        image_id = str(getattr(worker, "docker_image_id", "") or "").strip() or None
        return SpecialistProfile(
            profile_id=legacy_profile_id(worker_id),
            name=str(getattr(worker, "worker_name", "") or f"Specialist {worker_id}").strip(),
            specialist_type=str(getattr(worker, "worker_type", "") or "specialist").strip(),
            persona_prompt=str(getattr(worker, "persona_prompt", "") or "").strip(),
            legacy_worker_id=worker_id,
            environment_version_id=image_id,
            source_kind="legacy_worker",
            created_at=_iso(getattr(worker, "created_at", None)),
            updated_at=_iso(getattr(worker, "updated_at", None)),
        )

    def get_profile(self, profile_id: str) -> SpecialistProfile | None:
        worker_id = legacy_worker_id_from_profile_id(profile_id)
        if worker_id is None:
            return None
        worker = self._registry.get_worker_record(worker_id)
        return self._from_worker(worker) if worker is not None else None

    def list_profiles(self, *, saved_only: bool = True, limit: int = 500) -> list[SpecialistProfile]:
        workers = self._registry.list_worker_records(
            saved_only=bool(saved_only),
            limit=max(1, min(int(limit or 500), 2000)),
        )
        return [self._from_worker(worker) for worker in workers]

    def _legacy_workspace(self, worker_id: int) -> Path:
        return self._project_root / "instance" / "biolab_registry" / "workers" / str(int(worker_id))

    def materialize_instance_workspace(self, profile: SpecialistProfile, target_workspace: str | Path) -> Path:
        """Copy Profile bootstrap assets into an instance-owned workspace."""
        if not profile.legacy_worker_id:
            raise ValueError(f"Profile {profile.profile_id} has no runtime-compatible legacy_worker_id")
        worker = self._registry.get_worker_record(profile.legacy_worker_id)
        if worker is None:
            raise ValueError(f"Legacy Worker not found for Profile {profile.profile_id}")
        self._registry.ensure_worker_openclaw_workspace(worker)

        source = self._legacy_workspace(profile.legacy_worker_id)
        target = Path(target_workspace).resolve()
        target.mkdir(parents=True, exist_ok=True)

        for filename in PROFILE_WORKSPACE_FILES:
            source_file = source / filename
            if source_file.is_file() and not source_file.is_symlink():
                shutil.copy2(source_file, target / filename)

        source_skills = source / "skills"
        target_skills = target / "skills"
        if source_skills.is_dir() and not source_skills.is_symlink():
            shutil.copytree(
                source_skills,
                target_skills,
                dirs_exist_ok=True,
                symlinks=False,
                ignore_dangling_symlinks=True,
            )
        else:
            target_skills.mkdir(parents=True, exist_ok=True)
        return target

    def refresh_management_workspace(
        self,
        profile: SpecialistProfile,
        target_workspace: str | Path,
    ) -> Path:
        """Refresh the disposable Manage mount from the authoritative Profile.

        Unlike project-instance sync this is not a user merge operation: the
        management workspace is only a live control mount, so governed files
        must exactly reflect the Profile at the start of every management turn.
        Scratch files such as ``media/**`` remain untouched.
        """
        if not profile.legacy_worker_id:
            raise ValueError(f"Profile {profile.profile_id} has no legacy worker")
        worker = self._registry.get_worker_record(profile.legacy_worker_id)
        if worker is None:
            raise ValueError(f"Legacy Worker not found for Profile {profile.profile_id}")
        self._registry.ensure_worker_openclaw_workspace(worker)
        source = self._legacy_workspace(profile.legacy_worker_id)
        target = Path(target_workspace).resolve()
        target.mkdir(parents=True, exist_ok=True)

        with _PROFILE_WORKSPACE_PUBLISH_LOCK:
            for filename in PROFILE_WORKSPACE_FILES:
                source_file = source / filename
                target_file = target / filename
                if source_file.is_file() and not source_file.is_symlink():
                    self._copy_file_atomic(source_file, target_file)
                elif target_file.is_file() and not target_file.is_symlink():
                    target_file.unlink()

            source_skills = source / "skills"
            target_skills = target / "skills"
            staged = target / f".skills.{uuid.uuid4().hex}.management-refresh"
            if source_skills.is_dir() and not source_skills.is_symlink():
                shutil.copytree(
                    source_skills,
                    staged,
                    symlinks=False,
                    ignore_dangling_symlinks=True,
                )
            else:
                staged.mkdir(parents=True, exist_ok=False)
            if target_skills.exists() or target_skills.is_symlink():
                if target_skills.is_symlink() or not target_skills.is_dir():
                    raise ValueError("Management Specialist skills path is not a safe directory")
                shutil.rmtree(target_skills)
            os.replace(staged, target_skills)
        return target

    @staticmethod
    def managed_workspace_snapshot(workspace: str | Path) -> dict[str, str]:
        """Hash Profile-governed files in one management workspace.

        The management container may create arbitrary scratch files.  Only the
        OpenClaw-style Profile documents and ``skills/**`` are eligible for
        write-through to the reusable Specialist Profile.
        """
        root = Path(workspace).resolve()
        snapshot: dict[str, str] = {}

        def _record(path: Path, relative: str) -> None:
            if not path.is_file() or path.is_symlink():
                return
            digest = hashlib.sha256()
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                    digest.update(chunk)
            snapshot[relative] = digest.hexdigest()

        for filename in PROFILE_WORKSPACE_FILES:
            _record(root / filename, filename)

        skills_root = root / "skills"
        if skills_root.is_dir() and not skills_root.is_symlink():
            for path in sorted(skills_root.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                _record(path, path.relative_to(root).as_posix())
        return snapshot

    @staticmethod
    def _scope_snapshot(snapshot: dict[str, str], scope: str) -> dict[str, str]:
        clean_scope = str(scope or "").strip().lower()
        if clean_scope == "skills":
            return {
                path: digest
                for path, digest in snapshot.items()
                if str(path).startswith("skills/")
            }
        return {
            path: digest
            for path, digest in snapshot.items()
            if not str(path).startswith("skills/")
        }

    @staticmethod
    def _snapshot_changes(
        current: dict[str, str],
        baseline: dict[str, str],
        *,
        scope: str,
    ) -> list[dict[str, str]]:
        rows: list[dict[str, str]] = []
        for path in sorted(set(current) | set(baseline)):
            before = baseline.get(path)
            after = current.get(path)
            if before == after:
                continue
            change = "added" if before is None else ("deleted" if after is None else "modified")
            row = {"path": path, "change": change, "scope": scope}
            if scope == "skills":
                parts = Path(path).parts
                if len(parts) > 1:
                    row["skill_id"] = str(parts[1])
            rows.append(row)
        return rows

    @staticmethod
    def _environment_dirty_path(workspace: str | Path) -> Path:
        return Path(workspace).resolve() / ".specialist" / "project-environment-modified.json"

    def read_environment_dirty(self, workspace: str | Path) -> dict[str, Any]:
        path = self._environment_dirty_path(workspace)
        if not path.is_file() or path.is_symlink():
            return {}
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def mark_environment_dirty(
        self,
        workspace: str | Path,
        *,
        changes: list[dict[str, Any]] | None = None,
        source: str = "tool_call",
    ) -> dict[str, Any]:
        path = self._environment_dirty_path(workspace)
        previous = self.read_environment_dirty(workspace)
        accumulated = [
            row for row in (previous.get("changes") or []) if isinstance(row, dict)
        ]
        accumulated.extend(row for row in (changes or []) if isinstance(row, dict))
        payload = {
            "modified": True,
            "source": str(source or "tool_call").strip() or "tool_call",
            "modified_at": utc_now_iso(),
            "changes": accumulated[-100:],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return payload

    def clear_environment_dirty(self, workspace: str | Path) -> None:
        self._environment_dirty_path(workspace).unlink(missing_ok=True)

    @staticmethod
    def _is_managed_profile_relative_path(relative_path: str) -> bool:
        clean = str(relative_path or "").strip().replace("\\", "/")
        if clean in PROFILE_WORKSPACE_FILES:
            return True
        parts = Path(clean).parts
        return bool(parts and parts[0] == "skills" and all(part not in {"", ".", ".."} for part in parts))

    @staticmethod
    def _copy_file_atomic(source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        temporary = destination.with_name(f".{destination.name}.{uuid.uuid4().hex}.tmp")
        try:
            shutil.copy2(source, temporary)
            os.replace(temporary, destination)
        finally:
            temporary.unlink(missing_ok=True)

    def publish_management_workspace_changes(
        self,
        profile: SpecialistProfile,
        source_workspace: str | Path,
        *,
        previous_snapshot: dict[str, str],
    ) -> dict[str, Any]:
        """Publish changed management files into the reusable Profile.

        This is the reverse of project-instance sync: Manage Specialist owns
        the Profile, while BioLab project instances remain explicit snapshots.
        A backup is retained outside the visible worker workspace before any
        existing Profile file is replaced or removed.
        """
        if not profile.legacy_worker_id:
            raise ValueError(f"Profile {profile.profile_id} has no legacy worker")
        worker = self._registry.get_worker_record(profile.legacy_worker_id)
        if worker is None:
            raise ValueError(f"Legacy Worker not found for Profile {profile.profile_id}")

        source = Path(source_workspace).resolve()
        if not source.is_dir() or source.is_symlink():
            raise ValueError("Management workspace is not a safe directory")
        before = dict(previous_snapshot or {})
        current = self.managed_workspace_snapshot(source)
        changed_paths = sorted(
            relative
            for relative in set(before) | set(current)
            if before.get(relative) != current.get(relative)
            and self._is_managed_profile_relative_path(relative)
        )
        profile_changes = self._snapshot_changes(
            self._scope_snapshot(current, "config"),
            self._scope_snapshot(before, "config"),
            scope="config",
        )
        profile_changes.extend(self._snapshot_changes(
            self._scope_snapshot(current, "skills"),
            self._scope_snapshot(before, "skills"),
            scope="skills",
        ))
        if not changed_paths:
            return {
                "profile_changed": False,
                "changed_paths": [],
                "profile_changes": [],
                "backup_path": None,
                "profile_updated_at": profile.updated_at,
                "snapshot": current,
            }

        target = self._legacy_workspace(profile.legacy_worker_id)
        target.mkdir(parents=True, exist_ok=True)
        backup = (
            self._project_root
            / "instance"
            / "biolab_registry"
            / "profile_workspace_backups"
            / str(profile.legacy_worker_id)
            / uuid.uuid4().hex
        )

        with _PROFILE_WORKSPACE_PUBLISH_LOCK:
            for relative in changed_paths:
                source_path = source / Path(relative)
                target_path = target / Path(relative)
                try:
                    source_path.resolve().relative_to(source)
                    target_path.resolve().relative_to(target)
                except ValueError as exc:
                    raise ValueError("Managed Profile path escaped its workspace") from exc

                if target_path.is_file() and not target_path.is_symlink():
                    self._copy_file_atomic(target_path, backup / relative)

                if source_path.is_file() and not source_path.is_symlink():
                    self._copy_file_atomic(source_path, target_path)
                elif relative.startswith("skills/"):
                    if target_path.is_file() and not target_path.is_symlink():
                        target_path.unlink()
                else:
                    # Core Profile files are required bootstrap documents.  A
                    # delete means reset-to-template, not a permanently broken
                    # Profile; ensure_worker_openclaw_workspace recreates it.
                    if target_path.is_file() and not target_path.is_symlink():
                        target_path.unlink()

            # Remove empty skill directories left by file-level deletions.
            target_skills = target / "skills"
            if target_skills.is_dir() and not target_skills.is_symlink():
                for directory in sorted(
                    (item for item in target_skills.rglob("*") if item.is_dir()),
                    key=lambda item: len(item.parts),
                    reverse=True,
                ):
                    try:
                        directory.rmdir()
                    except OSError:
                        pass

            update_worker = getattr(self._registry, "update_worker_record", None)
            if callable(update_worker):
                update_worker(profile.legacy_worker_id)
            else:
                self._registry.ensure_worker_openclaw_workspace(worker)

            refreshed_profile = self.get_profile(profile.profile_id) or profile

            # Core-file deletion may have been normalized back to a bootstrap
            # template. Mirror the authoritative result into the live management
            # mount so subsequent shell/file calls observe exactly what was saved.
            for relative in changed_paths:
                authoritative = target / Path(relative)
                live = source / Path(relative)
                if authoritative.is_file() and not authoritative.is_symlink():
                    self._copy_file_atomic(authoritative, live)

        return {
            "profile_changed": True,
            "changed_paths": changed_paths,
            "profile_changes": profile_changes,
            "backup_path": str(backup) if backup.exists() else None,
            "profile_updated_at": refreshed_profile.updated_at,
            "snapshot": self.managed_workspace_snapshot(source),
        }

    @staticmethod
    def _workspace_digest(root: Path, *, files: tuple[str, ...] | None = None) -> str:
        digest = hashlib.sha256()
        if files is not None:
            for filename in files:
                path = root / filename
                digest.update(filename.encode("utf-8"))
                if not path.is_file() or path.is_symlink():
                    digest.update(b"\0missing")
                    continue
                digest.update(b"\0file\0")
                digest.update(path.read_bytes())
            return digest.hexdigest()

        if not root.is_dir() or root.is_symlink():
            digest.update(b"missing-directory")
            return digest.hexdigest()
        for path in sorted(
            (
                item
                for item in root.rglob("*")
                if item.is_file() and not item.is_symlink()
            ),
            key=lambda item: item.relative_to(root).as_posix(),
        ):
            relative = path.relative_to(root).as_posix()
            digest.update(relative.encode("utf-8"))
            digest.update(b"\0")
            digest.update(path.read_bytes())
            digest.update(b"\0")
        return digest.hexdigest()

    @staticmethod
    def _sync_receipt_path(target_workspace: str | Path) -> Path:
        return Path(target_workspace).resolve() / ".specialist" / "profile-sync-state.json"

    def read_sync_receipt(self, target_workspace: str | Path) -> dict[str, Any]:
        path = self._sync_receipt_path(target_workspace)
        if not path.is_file() or path.is_symlink():
            return {}
        try:
            with path.open("r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return {}
        return payload if isinstance(payload, dict) else {}

    def record_sync_receipt(
        self,
        profile: SpecialistProfile,
        target_workspace: str | Path,
        *,
        items: tuple[str, ...],
        environment_version_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist a user-visible receipt without changing Profile comparison inputs."""
        allowed_items = {"config", "skills", "environment"}
        selected = tuple(dict.fromkeys(item for item in items if item in allowed_items))
        if not selected:
            return self.read_sync_receipt(target_workspace)
        now = utc_now_iso()
        payload = self.read_sync_receipt(target_workspace)
        workspace_snapshot = self.managed_workspace_snapshot(target_workspace)
        item_states = payload.get("items")
        if not isinstance(item_states, dict):
            item_states = {}
        for item in selected:
            item_state: dict[str, Any] = {
                "synced_at": now,
                "profile_updated_at": profile.updated_at,
            }
            if item == "environment":
                item_state["environment_version_id"] = (
                    str(environment_version_id or "").strip() or None
                )
            elif item in {"config", "skills"}:
                item_state["baseline_manifest"] = self._scope_snapshot(
                    workspace_snapshot,
                    item,
                )
            item_states[item] = item_state
        receipt = {
            "profile_id": profile.profile_id,
            "last_sync_at": now,
            "last_sync_items": list(selected),
            "items": item_states,
        }
        path = self._sync_receipt_path(target_workspace)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with temporary.open("w", encoding="utf-8") as handle:
                json.dump(receipt, handle, ensure_ascii=False, indent=2)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        return receipt

    def workspace_sync_status(
        self,
        profile: SpecialistProfile,
        target_workspace: str | Path,
    ) -> dict[str, Any]:
        """Compare the reusable Profile workspace with one project snapshot."""
        if not profile.legacy_worker_id:
            raise ValueError(f"Profile {profile.profile_id} has no legacy worker")
        worker = self._registry.get_worker_record(profile.legacy_worker_id)
        if worker is None:
            raise ValueError(f"Legacy Worker not found for Profile {profile.profile_id}")
        self._registry.ensure_worker_openclaw_workspace(worker)
        source = self._legacy_workspace(profile.legacy_worker_id)
        target = Path(target_workspace).resolve()
        source_snapshot = self.managed_workspace_snapshot(source)
        target_snapshot = self.managed_workspace_snapshot(target)
        source_config = self._scope_snapshot(source_snapshot, "config")
        target_config = self._scope_snapshot(target_snapshot, "config")
        source_skills = self._scope_snapshot(source_snapshot, "skills")
        target_skills = self._scope_snapshot(target_snapshot, "skills")
        source_config_digest = self._workspace_digest(
            source,
            files=PROFILE_WORKSPACE_FILES,
        )
        target_config_digest = self._workspace_digest(
            target,
            files=PROFILE_WORKSPACE_FILES,
        )
        source_skills_digest = self._workspace_digest(source / "skills")
        target_skills_digest = self._workspace_digest(target / "skills")
        receipt = self.read_sync_receipt(target)
        item_states = receipt.get("items") if isinstance(receipt.get("items"), dict) else {}
        config_state = item_states.get("config") if isinstance(item_states.get("config"), dict) else {}
        skills_state = item_states.get("skills") if isinstance(item_states.get("skills"), dict) else {}
        baseline_config = config_state.get("baseline_manifest")
        baseline_skills = skills_state.get("baseline_manifest")
        config_baseline_known = isinstance(baseline_config, dict)
        skills_baseline_known = isinstance(baseline_skills, dict)
        if not config_baseline_known:
            baseline_config = source_config if source_config == target_config else source_config
        if not skills_baseline_known:
            baseline_skills = source_skills if source_skills == target_skills else source_skills
        local_config_changes = self._snapshot_changes(
            target_config,
            baseline_config,
            scope="config",
        )
        local_skill_changes = self._snapshot_changes(
            target_skills,
            baseline_skills,
            scope="skills",
        )
        center_config_changes = self._snapshot_changes(
            source_config,
            baseline_config,
            scope="config",
        )
        center_skill_changes = self._snapshot_changes(
            source_skills,
            baseline_skills,
            scope="skills",
        )
        local_paths = {row["path"] for row in local_config_changes + local_skill_changes}
        center_paths = {row["path"] for row in center_config_changes + center_skill_changes}
        conflict_paths = sorted(
            path
            for path in local_paths & center_paths
            if target_snapshot.get(path) != source_snapshot.get(path)
        )
        project_modified = bool(local_paths)
        center_modified = bool(center_paths)
        if conflict_paths or (project_modified and center_modified):
            workspace_state = "diverged"
        elif project_modified:
            workspace_state = "project_modified"
        elif center_modified:
            workspace_state = "center_modified"
        else:
            workspace_state = "clean"
        return {
            "config_digest": target_config_digest,
            "latest_config_digest": source_config_digest,
            "skills_digest": target_skills_digest,
            "latest_skills_digest": source_skills_digest,
            "config_update_available": source_config_digest != target_config_digest,
            "skills_update_available": source_skills_digest != target_skills_digest,
            "project_modified": project_modified,
            "project_config_modified": bool(local_config_changes),
            "project_skills_modified": bool(local_skill_changes),
            "center_modified": center_modified,
            "workspace_state": workspace_state,
            "baseline_known": config_baseline_known and skills_baseline_known,
            "local_config_changes": local_config_changes,
            "local_skill_changes": local_skill_changes,
            "local_changed_paths": sorted(local_paths),
            "center_changed_paths": sorted(center_paths),
            "conflict_paths": conflict_paths,
            "last_sync_at": receipt.get("last_sync_at"),
            "last_sync_items": receipt.get("last_sync_items") or [],
            "last_sync_item_status": receipt.get("items") or {},
        }

    def promote_instance_workspace(
        self,
        profile: SpecialistProfile,
        source_workspace: str | Path,
        *,
        promote_config: bool,
        promote_skills: bool,
    ) -> dict[str, Any]:
        """Promote selected project-owned files into a reusable Specialist Profile."""
        if not promote_config and not promote_skills:
            return {"config_promoted": False, "skills_promoted": False, "backup_path": None}
        if not profile.legacy_worker_id:
            raise ValueError(f"Profile {profile.profile_id} has no legacy worker")
        worker = self._registry.get_worker_record(profile.legacy_worker_id)
        if worker is None:
            raise ValueError(f"Legacy Worker not found for Profile {profile.profile_id}")
        self._registry.ensure_worker_openclaw_workspace(worker)
        source = Path(source_workspace).resolve()
        if not source.is_dir() or source.is_symlink():
            raise ValueError("Project Specialist workspace is not a safe directory")
        target = self._legacy_workspace(profile.legacy_worker_id)
        target.mkdir(parents=True, exist_ok=True)
        backup = (
            self._project_root
            / "instance"
            / "biolab_registry"
            / "profile_workspace_backups"
            / str(profile.legacy_worker_id)
            / uuid.uuid4().hex
        )
        backup.mkdir(parents=True, exist_ok=False)

        with _PROFILE_WORKSPACE_PUBLISH_LOCK:
            if promote_config:
                config_backup = backup / "config"
                config_backup.mkdir(parents=True, exist_ok=True)
                for filename in PROFILE_WORKSPACE_FILES:
                    source_file = source / filename
                    target_file = target / filename
                    if target_file.is_file() and not target_file.is_symlink():
                        self._copy_file_atomic(target_file, config_backup / filename)
                    if source_file.is_file() and not source_file.is_symlink():
                        self._copy_file_atomic(source_file, target_file)
                    elif target_file.is_file() and not target_file.is_symlink():
                        target_file.unlink()

            if promote_skills:
                source_skills = source / "skills"
                target_skills = target / "skills"
                skills_backup = backup / "skills"
                if target_skills.is_dir() and not target_skills.is_symlink():
                    shutil.copytree(
                        target_skills,
                        skills_backup,
                        symlinks=False,
                        ignore_dangling_symlinks=True,
                    )
                staged = target / f".skills.{uuid.uuid4().hex}.promotion"
                if source_skills.is_dir() and not source_skills.is_symlink():
                    shutil.copytree(
                        source_skills,
                        staged,
                        symlinks=False,
                        ignore_dangling_symlinks=True,
                    )
                else:
                    staged.mkdir(parents=True, exist_ok=False)
                if target_skills.exists() or target_skills.is_symlink():
                    if target_skills.is_symlink() or not target_skills.is_dir():
                        raise ValueError("Specialist Profile skills path is not a safe directory")
                    shutil.rmtree(target_skills)
                os.replace(staged, target_skills)

            update_worker = getattr(self._registry, "update_worker_record", None)
            if callable(update_worker):
                update_worker(profile.legacy_worker_id)

        refreshed = self.get_profile(profile.profile_id) or profile
        self.record_sync_receipt(
            refreshed,
            source,
            items=tuple(
                item
                for item, enabled in (("config", promote_config), ("skills", promote_skills))
                if enabled
            ),
        )
        return {
            "config_promoted": bool(promote_config),
            "skills_promoted": bool(promote_skills),
            "backup_path": str(backup),
            **self.workspace_sync_status(refreshed, source),
        }

    def sync_instance_workspace(
        self,
        profile: SpecialistProfile,
        target_workspace: str | Path,
        *,
        sync_config: bool,
        sync_skills: bool,
    ) -> dict[str, Any]:
        """Explicitly refresh selected Profile assets in a project-owned snapshot.

        A backup is retained below ``.specialist/profile-sync-backups`` so this
        user-authorized overwrite remains locally recoverable.
        """
        if not sync_config and not sync_skills:
            return {"config_synced": False, "skills_synced": False, "backup_path": None}
        if not profile.legacy_worker_id:
            raise ValueError(f"Profile {profile.profile_id} has no legacy worker")
        worker = self._registry.get_worker_record(profile.legacy_worker_id)
        if worker is None:
            raise ValueError(f"Legacy Worker not found for Profile {profile.profile_id}")
        self._registry.ensure_worker_openclaw_workspace(worker)

        source = self._legacy_workspace(profile.legacy_worker_id)
        target = Path(target_workspace).resolve()
        target.mkdir(parents=True, exist_ok=True)
        backup = target / ".specialist" / "profile-sync-backups" / uuid.uuid4().hex
        backup.mkdir(parents=True, exist_ok=False)

        if sync_config:
            config_backup = backup / "config"
            config_backup.mkdir(parents=True, exist_ok=True)
            for filename in PROFILE_WORKSPACE_FILES:
                source_file = source / filename
                target_file = target / filename
                if target_file.is_file() and not target_file.is_symlink():
                    shutil.copy2(target_file, config_backup / filename)
                if source_file.is_file() and not source_file.is_symlink():
                    temporary = target / f".{filename}.{uuid.uuid4().hex}.sync"
                    shutil.copy2(source_file, temporary)
                    os.replace(temporary, target_file)
                elif target_file.exists() or target_file.is_symlink():
                    target_file.unlink()

        if sync_skills:
            source_skills = source / "skills"
            target_skills = target / "skills"
            skills_backup = backup / "skills"
            if target_skills.is_dir() and not target_skills.is_symlink():
                shutil.copytree(
                    target_skills,
                    skills_backup,
                    symlinks=False,
                    ignore_dangling_symlinks=True,
                )
            staged = target / f".skills.{uuid.uuid4().hex}.sync"
            if source_skills.is_dir() and not source_skills.is_symlink():
                shutil.copytree(
                    source_skills,
                    staged,
                    symlinks=False,
                    ignore_dangling_symlinks=True,
                )
            else:
                staged.mkdir(parents=True, exist_ok=False)
            if target_skills.exists():
                if target_skills.is_symlink() or not target_skills.is_dir():
                    raise ValueError("Project Specialist skills path is not a safe directory")
                shutil.rmtree(target_skills)
            os.replace(staged, target_skills)

        self.record_sync_receipt(
            profile,
            target,
            items=tuple(
                item
                for item, enabled in (
                    ("config", sync_config),
                    ("skills", sync_skills),
                )
                if enabled
            ),
        )
        return {
            "config_synced": bool(sync_config),
            "skills_synced": bool(sync_skills),
            "backup_path": str(backup),
            **self.workspace_sync_status(profile, target),
        }
