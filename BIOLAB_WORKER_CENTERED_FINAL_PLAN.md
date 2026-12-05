# BioLab Worker-centered Final State

## Final architecture

BioLab is now a **Worker-centered project workspace**:

```text
User ↔ Primary Worker ↔ Project Flow Service ↔ PlanGraph / BioFlow / Artifacts
```

Core rules:

- **Primary Worker is the only main LLM decision maker.**
- **Project Flow Service is deterministic state infrastructure**, not an LLM planner, supervisor, or second brain.
- Worker updates project state through hidden `<project_flow_delta>...</project_flow_delta>` blocks only when the visible reply changes the project flow.
- Project Flow persists constrained deltas/full plans, publishes plan updates, streams plan changes, and records task runtime reports.
- Completed work requires evidence/output; proposed work remains tentative.

## Removed runtime paths

Removed from active runtime:

- Dr.Bio project chat runtime.
- Legacy allocator LLM planner.
- Legacy `/api/allocator` blueprint and all `/api/allocator/*` routes.
- `backend/routes/allocator_routes.py`.
- `backend/services/biolab/allocator/allocator_plan_service.py`.
- `backend/prompts/allocator_system_prompt.txt`.
- `backend/prompts/pi_system_prompt.txt`.
- `backend/skills/biolab/call_allocator/`.

Legacy behavior:

- `/api/biolab/chat` remains only as `410 Gone` for removed legacy project chat.
- `/api/allocator/*` is no longer registered and returns 404.

## Current Project Flow APIs

Plan state:

- `GET /api/biolab/project-flow/plan`
- `POST /api/biolab/project-flow/plan`
- `GET /api/biolab/project-flow/plan/stream`

Task runtime report:

- `POST /api/biolab/project-flow/report_task_start`
- `POST /api/biolab/project-flow/report_task_success`
- `POST /api/biolab/project-flow/report_task_failure`

Implementation:

- `backend/routes/project_flow_routes.py`
- `backend/services/biolab/project_flow_service.py`
- `backend/services/biolab/project_flow_report_service.py`

## Settings final state

BioLab Settings no longer expose or output legacy allocator/PI route fields:

- no `biolab_allocator`
- no `biolab_pi`
- no allocator token budget
- no allocator memory section
- no `allocator_focus_nodes`
- token budget key is now `primary_worker`, not `pi`

Current BioLab token budgets:

- `primary_worker`
- `worker`

Current BioLab memory long-term keys:

- `primary_worker`
- `worker`

## Frontend final state

BioLab frontend reads and streams plans through Project Flow endpoints.
Dr.Bio chat UI and allocator-facing controls are removed.
Settings labels now refer to Primary Worker / Project Flow / Worker Execution.

## Verification evidence

Recent verification included:

- `py_compile` for touched backend modules.
- `tests/test_project_flow_report_routes.py` lifecycle coverage.
- `tests/test_project_flow_service.py`.
- `tests/test_worker_routes.py`.
- `tests/test_system_settings_routes.py`.
- `tests/test_biolab_context_and_branch_tree.py`.
- frontend `npm --prefix front_archive run build`.
- runtime health check: `/api/healthz` returns 200.
- runtime Project Flow report validation: `/api/biolab/project-flow/report_task_success` returns expected 400 on empty payload.
- runtime legacy allocator checks: `/api/allocator/plan` and `/api/allocator/report_task_success` return 404.

## Remaining non-blocking maintenance debt

These are broader maintainability tasks, not blockers for Worker-centered BioLab:

- `worker_routes.py` is still large and should eventually be split by domain.
- BioLab frontend `index.tsx` remains a heavy orchestration hub and should gradually move stateful logic into hooks/services.
- Some generic wording like `visible_to_pi` may remain as shared skill metadata; it is not an active Dr.Bio/Allocator runtime path.
