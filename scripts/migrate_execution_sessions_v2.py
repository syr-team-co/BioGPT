from __future__ import annotations

import argparse
import json
from pathlib import Path

from backend.services.biolab.worker.worker_execution_session_service import (
    migrate_execution_sessions_once,
)

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]


def _project_paths(values: list[str], *, all_projects: bool) -> list[Path]:
    rows = [Path(value).expanduser().resolve() for value in values if value.strip()]
    if all_projects:
        files_root = REPOSITORY_ROOT / "files"
        if files_root.is_dir():
            rows.extend(
                child.resolve()
                for child in files_root.iterdir()
                if child.is_dir()
                and (
                    (child / ".biolab" / "execution_sessions").is_dir()
                    or (child / ".biolab" / "sessions" / "execution").is_dir()
                )
            )
    unique: dict[str, Path] = {}
    for row in rows:
        unique[str(row)] = row
    return list(unique.values())


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Migrate historical BioLab Execution Sessions to schema v2."
    )
    parser.add_argument("project", nargs="*", help="Project directory to migrate")
    parser.add_argument(
        "--all",
        action="store_true",
        help="Migrate every project under the repository files directory",
    )
    args = parser.parse_args()
    projects = _project_paths(args.project, all_projects=args.all)
    if not projects:
        parser.error("provide a project path or use --all")

    results = []
    for project in projects:
        result = migrate_execution_sessions_once(str(project))
        results.append({"project_path": str(project), **result})
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
