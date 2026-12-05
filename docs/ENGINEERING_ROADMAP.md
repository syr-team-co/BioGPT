# Engineering Roadmap

## MapCore Architecture (deployed to Bladder_scRNA, 2026-10-02)

- Central PostgreSQL HiRes with transactional versions, dependencies, changes and
  idempotent planning/goal/file/execution commands; no legacy fallback on failure.
- Awareness delivers bounded LowRes plus separate changes to each Chat Session
  generation. Live Chat and both tool protocols are connected; execution has no cursor.
- Native Docker Runtime dispatch, parallel slots, exact process-group stop,
  boundary-acknowledged pause, durable traces/checkpoints and restart recovery.
- File Service handles approved move/trash/restore, whole-task relocation/recycle/
  merge, verified output publication and bounded external-change reconciliation.
- Workspace/canvas/cards/goals/task catalog/history and Chat conclusions read SQL.
  Legacy portable import/direct PATCH/per-run deletion are deliberately retired
  in native mode, not silently delegated to old writers.
- Offline migration compared 838 entities and preserved source metadata. Private
  PostgreSQL deployed; SQL backup actually restored into an isolated test DB.
- Real Docker E2E uses controlled model/reviewer responses, not a fresh biological
  analysis or a live-provider test. Activation remains explicit per project.
- Architecture, validation and rollback boundaries: `docs/mapcore_architecture.md`.

## Specialist Package System V1 (completed 2026-08-11)
- Added project-scoped Package Manifest with optimistic revision control and exact Package Lock generation from instance-local runtime evidence.
- Added immutable, content-addressed Environment Versions with parent lineage, Docker image references, immutable Manifest/Lock snapshots, and append-only binding history.
- Added explicit activation/rollback with `environment_binding_version` conflict protection while preserving the legacy Docker image field for Runtime compatibility.
- Routed Worker snapshots and runtime dependency image promotion through the canonical environment lifecycle, with a visible compatibility warning for incomplete legacy package evidence.
- Replaced the primary embedded Worker Package Manager with a Specialist Studio package environment UI; the legacy builder remains isolated as a compatibility workspace.
- Architecture details: `docs/specialist_package_system_architecture.md`.

## Project platform V2 baseline (completed 2026-08-11)
- Added a durable Project Service with stable Gateway-owned `project_id` and atomic, versioned project metadata.
- Added the `/api/projects` product facade for project definition, cross-engine workspace aggregation, task confirmation/decline, and decision recording.
- Kept execution facts single-sourced: Observer owns tasks/decisions/timeline, Session owns logical continuity, Runtime owns replaceable resources, and Specialist System owns project instances.
- Replaced the `/projects` BioLab alias with Project Workspace V2: objective, needs-your-decision, in-progress work, recent outcomes, timeline, health, and resource counts.
- Preserved the mature BioLab surface behind `Open Project Lab` as the first Domain Pack compatibility mode.
- Added optimistic versions for project metadata and Task Proposal decisions.
- Architecture details: `docs/project_service_architecture.md`.

## Current baseline (completed)
- Centralized runtime config in `app_config.py`.
- Removed hardcoded secrets from runtime modules.
- Environment template added via `.env.example`.
- Frontend API endpoint URLs are env-driven.
- Added lint/test baseline files (`pyproject.toml`, `requirements-dev.txt`, `.pre-commit-config.yaml`).

## Next phase (recommended)
1. Split `app.py` into an app factory and feature modules:
   - `backend/app_factory.py`
   - `backend/models/*.py`
   - `backend/routes/*.py`
2. Replace wildcard imports (`from sql import *`, `from util import *`) with explicit imports.
3. Add service boundaries:
   - `services/planner_service.py`
   - `services/worker_service.py`
   - `services/context_service.py`
4. Add/maintain integration tests for current BioLab APIs:
   - `/api/biolab/project-flow/plan`
   - `/api/biolab/project-flow/report_task_*`
   - legacy `/api/biolab/chat` removal behavior
   - `/api/worker/execution-session/actions/confirm`
5. Add CI pipeline:
   - `ruff + pytest` for pull requests
   - optional Docker image build smoke test

## Data Layer (in progress)
- Alembic migration scaffold added (`alembic.ini`, `migrations/`).
- Baseline revision: `20260221_0001` for existing schema bootstrap.
- Second revision: `20260221_0002` adds performance/safety indexes and constraints:
  - `messages(conversation_id, sequence)` (unique when safe; fallback index otherwise)
  - `jobs(file_id, status)` index
- Repository migration started:
  - `backend/repositories/chat_repository.py`
  - `backend/repositories/user_path_repository.py`
- `sql.py` now delegates chat/user-path database access to repository layer.

## Quality gates
- No hardcoded secrets in source.
- All runtime config comes from environment variables.
- Lint + tests must pass before merge.
- Every API change must include at least one test.
