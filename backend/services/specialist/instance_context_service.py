from __future__ import annotations

import json
import os
import threading
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any

from backend.services.biolab.worker.worker_skill_registry_service import (
    load_worker_skill_records,
)
from backend.services.shared.user_settings_service import (
    get_worker_skill_runtime_settings,
)
from backend.services.specialist.domain import (
    ProjectSpecialistInstance,
    SpecialistInstancePackage,
    SpecialistProfile,
    utc_now_iso,
)

CONTEXT_SCHEMA = "syrbiogpt.specialist.instance-context.v1"
PACKAGE_SCHEMA = "syrbiogpt.specialist.instance-packages.v1"
_WRITE_LOCK = threading.RLock()


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _read_json(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _skill_instruction_body(markdown: str) -> str:
    text = str(markdown or "").strip()
    if not text.startswith("---"):
        return text
    parts = text.split("---", 2)
    return parts[2].strip() if len(parts) == 3 else text


class SpecialistInstanceContextService:
    """Owns mutable capability state that must never leak across instances."""

    @staticmethod
    def context_root(instance: ProjectSpecialistInstance) -> Path:
        workspace = Path(instance.workspace_path).resolve()
        if not workspace.is_dir():
            raise ValueError(f"Specialist workspace does not exist: {workspace}")
        return workspace / ".specialist"

    @classmethod
    def snapshot_file(cls, instance: ProjectSpecialistInstance) -> Path:
        return cls.context_root(instance) / "capability_snapshot.json"

    @classmethod
    def packages_file(cls, instance: ProjectSpecialistInstance) -> Path:
        return cls.context_root(instance) / "runtime_packages.json"

    def initialize_instance(
        self,
        instance: ProjectSpecialistInstance,
        profile: SpecialistProfile | None = None,
    ) -> dict[str, Any]:
        """Create immutable-origin metadata and an empty instance package ledger."""
        with _WRITE_LOCK:
            snapshot_path = self.snapshot_file(instance)
            snapshot = _read_json(snapshot_path)
            if not snapshot:
                now = utc_now_iso()
                snapshot = {
                    "schema": CONTEXT_SCHEMA,
                    "instance_id": instance.instance_id,
                    "profile_id": instance.profile_id,
                    "roster_entry_id": instance.roster_entry_id,
                    "source_kind": getattr(profile, "source_kind", None),
                    "legacy_worker_id": instance.legacy_worker_id,
                    "environment_version_id": instance.environment_version_id,
                    "persona_prompt": instance.persona_prompt,
                    "inheritance_mode": "snapshot",
                    "materialized_at": now,
                }
                _write_json_atomic(snapshot_path, snapshot)

            packages_path = self.packages_file(instance)
            if not packages_path.is_file():
                _write_json_atomic(
                    packages_path,
                    {
                        "schema": PACKAGE_SCHEMA,
                        "instance_id": instance.instance_id,
                        "profile_id": instance.profile_id,
                        "packages": [],
                        "updated_at": utc_now_iso(),
                    },
                )
            return snapshot

    def get_context_summary(self, instance: ProjectSpecialistInstance) -> dict[str, Any]:
        snapshot = self.initialize_instance(instance)
        skills = self.list_instance_skill_records(instance)
        packages = self.list_packages(instance)
        return {
            **snapshot,
            "workspace_path": instance.workspace_path,
            "skills_count": len(skills),
            "packages_count": len(packages),
            "packages": [item.to_dict() for item in packages],
        }

    def list_packages(
        self,
        instance: ProjectSpecialistInstance,
    ) -> list[SpecialistInstancePackage]:
        self.initialize_instance(instance)
        payload = _read_json(self.packages_file(instance))
        if str(payload.get("instance_id") or "").strip() != instance.instance_id:
            raise ValueError("Specialist package ledger does not belong to this instance")
        records: list[SpecialistInstancePackage] = []
        for row in payload.get("packages") or []:
            if not isinstance(row, dict):
                continue
            record = SpecialistInstancePackage.from_dict(row)
            if record.package_name:
                records.append(record)
        records.sort(key=lambda item: (item.package_type, item.package_name))
        return records

    def record_package(
        self,
        instance: ProjectSpecialistInstance,
        *,
        package_name: str,
        package_type: str = "python",
        version: str | None = None,
        source: str = "runtime",
        increment_count: bool = True,
    ) -> SpecialistInstancePackage | None:
        name = str(package_name or "").strip().lower()
        language = str(package_type or "python").strip().lower()
        language = language if language in {"python", "r"} else "python"
        if not name:
            return None
        with _WRITE_LOCK:
            records = self.list_packages(instance)
            now = utc_now_iso()
            matched = next(
                (
                    item
                    for item in records
                    if item.package_name == name and item.package_type == language
                ),
                None,
            )
            if matched is None:
                updated = SpecialistInstancePackage(
                    package_name=name,
                    package_type=language,
                    version_installed=str(version or "").strip() or None,
                    source=str(source or "runtime").strip() or "runtime",
                    usage_count=1,
                    first_seen_at=now,
                    last_seen_at=now,
                )
                records.append(updated)
            else:
                updated = replace(
                    matched,
                    version_installed=(
                        str(version or "").strip() or matched.version_installed
                    ),
                    source=str(source or matched.source).strip() or matched.source,
                    usage_count=(
                        matched.usage_count + 1 if increment_count else matched.usage_count
                    ),
                    last_seen_at=now,
                )
                records = [updated if item == matched else item for item in records]
            records.sort(key=lambda item: (item.package_type, item.package_name))
            _write_json_atomic(
                self.packages_file(instance),
                {
                    "schema": PACKAGE_SCHEMA,
                    "instance_id": instance.instance_id,
                    "profile_id": instance.profile_id,
                    "packages": [item.to_dict() for item in records],
                    "updated_at": now,
                },
            )
            return updated

    def record_packages(
        self,
        instance: ProjectSpecialistInstance,
        packages: list[dict[str, Any]],
        *,
        source: str = "runtime",
    ) -> int:
        recorded = 0
        for package in packages:
            if not isinstance(package, dict):
                continue
            row = self.record_package(
                instance,
                package_name=str(package.get("name") or ""),
                package_type=str(
                    package.get("language") or package.get("type") or "python"
                ),
                version=(str(package.get("version") or "").strip() or None),
                source=source,
            )
            if row is not None:
                recorded += 1
        return recorded

    def replace_packages(
        self,
        instance: ProjectSpecialistInstance,
        packages: list[dict[str, Any]],
        *,
        source: str = "profile-sync",
    ) -> list[SpecialistInstancePackage]:
        """Replace the observed ledger after an explicit immutable image switch."""
        normalized: dict[tuple[str, str], SpecialistInstancePackage] = {}
        now = utc_now_iso()
        for package in packages:
            if not isinstance(package, dict):
                continue
            name = str(package.get("package_name") or package.get("name") or "").strip().lower()
            package_type = str(
                package.get("package_type") or package.get("language") or "python"
            ).strip().lower()
            version = str(
                package.get("version") or package.get("version_installed") or ""
            ).strip()
            if not name or package_type not in {"python", "r", "system"} or not version:
                continue
            normalized[(package_type, name)] = SpecialistInstancePackage(
                package_name=name,
                package_type=package_type,
                version_installed=version,
                source=str(source or "profile-sync").strip() or "profile-sync",
                usage_count=1,
                first_seen_at=now,
                last_seen_at=now,
            )
        records = [normalized[key] for key in sorted(normalized)]
        with _WRITE_LOCK:
            self.initialize_instance(instance)
            _write_json_atomic(
                self.packages_file(instance),
                {
                    "schema": PACKAGE_SCHEMA,
                    "instance_id": instance.instance_id,
                    "profile_id": instance.profile_id,
                    "packages": [item.to_dict() for item in records],
                    "updated_at": now,
                },
            )
        return records

    def build_package_context_blocks(
        self,
        instance: ProjectSpecialistInstance,
        *,
        profile_base_block: str = "",
    ) -> tuple[str, str]:
        """Combine immutable image capabilities with this instance's runtime ledger."""
        records = self.list_packages(instance)
        runtime_block = ""
        if records:
            lines = [
                f"- {item.package_name} ({item.package_type})"
                + (f" v{item.version_installed}" if item.version_installed else "")
                + (f" [observed {item.usage_count}x]" if item.usage_count > 1 else "")
                for item in records[:100]
            ]
            runtime_block = "[Packages in This Specialist Instance]:\n" + "\n".join(lines)
        return str(profile_base_block or "").strip(), runtime_block

    def list_instance_skill_records(
        self,
        instance: ProjectSpecialistInstance,
    ) -> list[dict[str, Any]]:
        skills_root = Path(instance.workspace_path).resolve() / "skills"
        if not skills_root.is_dir():
            return []
        records: list[dict[str, Any]] = []
        for skill_dir in sorted(path for path in skills_root.iterdir() if path.is_dir()):
            raw = _read_json(skill_dir / "skill.json")
            manifest = _read_json(skill_dir / "syrbio.skill.json")
            skill_id = str(raw.get("id") or manifest.get("id") or skill_dir.name).strip()
            if not skill_id:
                continue
            enabled = bool(raw.get("enabled", manifest.get("enabled", True)))
            visible = bool(
                raw.get("visible_to_worker", manifest.get("visible_to_worker", True))
            )
            if not enabled or not visible:
                continue
            prompt_markdown = _read_text(skill_dir / "prompt.md")
            skill_markdown = _read_text(skill_dir / "SKILL.md")
            if not prompt_markdown:
                prompt_markdown = _skill_instruction_body(skill_markdown)
            records.append(
                {
                    **manifest,
                    **raw,
                    "id": skill_id,
                    "display_name": str(
                        raw.get("display_name")
                        or manifest.get("display_name")
                        or skill_id
                    ).strip(),
                    "description": str(
                        raw.get("description") or manifest.get("description") or ""
                    ).strip(),
                    "prompt_markdown": prompt_markdown,
                    "examples_markdown": _read_text(skill_dir / "examples.md"),
                    "skill_markdown": skill_markdown,
                    "skill_dir": str(skill_dir),
                    "source": {"kind": "specialist_instance_snapshot"},
                }
            )
        return records

    def select_reference_skill_records(
        self,
        instance: ProjectSpecialistInstance,
        *,
        skill_ids: list[str] | tuple[str, ...] | None = None,
        max_sections: int | None = None,
        max_chars: int | None = None,
    ) -> list[dict[str, Any]]:
        """Use built-ins plus the instance snapshot, with instance skills winning."""
        runtime_cfg = get_worker_skill_runtime_settings()
        section_limit = int(
            max_sections or runtime_cfg.get("execution_max_sections") or 6
        )
        char_limit = int(max_chars or runtime_cfg.get("execution_max_chars") or 4000)
        available_records = self.list_available_skill_records(instance)
        requested_ids = {
            str(item or "").strip()
            for item in list(skill_ids or [])
            if str(item or "").strip()
        }
        if skill_ids is not None:
            available_records = [
                record
                for record in available_records
                if str(record.get("id") or "").strip() in requested_ids
            ]
        selected: list[dict[str, Any]] = []
        total_chars = 0
        for record in available_records:
            if not bool(record.get("enabled", True)) or not bool(
                record.get("visible_to_worker", True)
            ):
                continue
            if str(record.get("type") or "").strip().lower() == "tool":
                continue
            skill_id = str(record.get("id") or "").strip()
            title = str(
                record.get("display_name") or skill_id or "skill"
            ).strip()
            prompt = str(record.get("prompt_markdown") or "").strip()
            examples = str(record.get("examples_markdown") or "").strip()
            if not prompt and not examples:
                continue
            parts = [f"## {title} ({skill_id})" if skill_id else f"## {title}"]
            if prompt:
                parts.append(prompt)
            if examples:
                parts.append("Examples:\n" + examples)
            section = "\n\n".join(parts).strip()
            if len(selected) >= max(1, section_limit):
                break
            if total_chars and total_chars + len(section) > max(500, char_limit):
                break
            item = dict(record)
            item["reference_section_text"] = section
            selected.append(item)
            total_chars += len(section)
        return selected

    def list_available_skill_records(
        self,
        instance: ProjectSpecialistInstance,
    ) -> list[dict[str, Any]]:
        """Return the exact Skill inventory available to one project snapshot."""

        instance_records = self.list_instance_skill_records(instance)
        seen = {
            str(item.get("id") or "").strip()
            for item in instance_records
            if str(item.get("id") or "").strip()
        }
        builtin_records = [
            item
            for item in load_worker_skill_records(worker_id=None)
            if str(item.get("id") or "").strip() not in seen
        ]
        return [*instance_records, *builtin_records]

    def build_skill_usage_prompt(
        self,
        instance: ProjectSpecialistInstance,
        *,
        skill_ids: list[str] | tuple[str, ...] | None = None,
        max_sections: int | None = None,
        max_chars: int | None = None,
        read_tool: str = "read_file",
    ) -> str:
        from backend.services.specialist.skill_catalog_service import catalog_from_records, render_skill_catalog

        requested_ids = {
            str(item or "").strip()
            for item in list(skill_ids or [])
            if str(item or "").strip()
        }
        available_records = [
            record
            for record in self.list_available_skill_records(instance)
            if bool(record.get("enabled", True))
            and bool(record.get("visible_to_worker", True))
            and str(record.get("type") or "").strip().lower() != "tool"
            and (
                skill_ids is None
                or str(record.get("id") or "").strip() in requested_ids
            )
        ]
        return render_skill_catalog(
            catalog_from_records(available_records, workspace_path=instance.workspace_path),
            read_tool=read_tool,
        )


specialist_instance_context = SpecialistInstanceContextService()
