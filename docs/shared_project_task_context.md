# Shared project task context

This document records the legacy file-backed context path and its earlier
measurements. Activated MapCore projects (including Bladder_scRNA since
2026-10-02) instead use SQL HiRes, Observer LowRes, separate change notices and
Chat-only cursors. See `mapcore_architecture.md` for the deployed architecture.
The sections below remain applicable to unmarked legacy projects.

Project Specialists keep independent Chat/Execution Sessions and Project Maps.
Task existence, execution status and result locations are shared facts, supplied
by Observer's `project_context` reader to both Project Chat and the Agent tool loop.
`project_task_context_service` remains a compatibility facade, including its
existing tool name and paginated response contract.
This is a context/read-model change, not another engine or a merged conversation.

## Sources and access

- Read canonical Execution Session actions across the bound project plus trusted
  Task Bundle run receipts, including completed originals behind cancelled updates.
- Exclude recycled tasks. Do not use old `plan.json` nodes as a status source and
  do not trust execution fields in editable `task_card.json` files.
- Inject a bounded metadata catalog each turn. `query_project_tasks` resolves an
  exact task number/action ID or searches titles, with pagination for tasks and
  output paths. Duplicate task numbers return candidates rather than choosing one.
- The tool is registered in Chat control tools and the Agent Tool Registry for
  native and JSON transports. Its project scope comes from the bound session,
  never from an LLM-supplied project path. It cannot run or modify another task.
- Reads do not migrate Sessions, repair graphs, scan result trees, invoke models,
  write metadata or start containers. Session decoding caches compact metadata by
  file modification time, size, inode and change time (including atomic
  same-size replacements). Artifact bodies remain on-demand reads.
- A `completed` execution record is not independent scientific verification and
  never counts as the user's Project Map acceptance. Stale Project Map text does
  not override current execution state.

## Per-turn Observer context pack

`ObserverEngine.build_context_pack` provides one deterministic read-only view.
It calls no model and does not infer task identities from conversation text.

- Project Map comes from the bound Specialist's Observer projection, including
  exact map/milestone IDs and human acceptance states. Gateway may supply the map
  it just read. It is separate from recorded task execution completion.
- The shared directory contains task number, stable action ID, short title,
  status/pause state and owner. It spans all Specialists; duplicate task numbers
  remain separate action IDs. Focus/active tasks precede other rows when bounded.
- Only a server-validated selected-task context includes the detailed plan,
  source version and pending proposal. Ordinary conversation queries relevant
  tasks through `query_project_tasks`; it does not receive every recent result.
  If that task is concurrently deleted or its version changes, the old selected
  plan is withheld and the context requests a fresh lookup.
- Selected evidence paths are deduplicated and resolved by File Service. Source
  action IDs remain attached. File bodies and scientific validation are not
  implied by the evidence index.
- The pack has a token-estimate ceiling (default 3,500, scaled to the Chat budget).
  Oversized plans are deferred intact to `project_tasks read_plan`. Omitted tasks,
  paths and milestones have explicit lookup/pagination instructions. The
  `query_project_tasks` tool supports `view=project_map` with a server-bound
  Specialist scope; the model cannot select a different Specialist's map.
- Chat no longer injects additional own-action JSON, canvas-assigned task lists,
  unrelated latest-result digests or automatically scanned historical scripts.
  An explicitly supplied script remains available to the selected conversation.
- `rendered_prompts/<scope>.context.json` records the Observer revision, section
  estimates, selected task and omissions. The existing `.txt` snapshot is still
  the fully rendered main system prompt.

Observer's ceiling applies to project facts, not to fixed rules, tools or the
conversation. Session request accounting now includes native tool schemas or the
JSON transport protocol in the actual last tool-loop request. `over_budget` is
reported honestly; this change does not silently discard user history, receipts,
permissions or tool definitions to force the whole request under a number.
All token numbers use the existing `ceil(characters / 4)` estimator and are not
provider billing counts. Existing final-answer receipt validation is unchanged.

### Recorded comparison (2026-09-26)

Replayed the saved Robin/T008 prompt from 2026-09-25 against current canonical
records, holding its identity/environment prefix constant, without an LLM call.
`python -m scripts.diagnose_observer_context PROJECT SNAPSHOT` reproduces this
read-only comparison. Counts below exclude conversation and tool declarations.

| Main system content | Before | After (estimated tokens) |
| --- | ---: | ---: |
| Whole main system prompt | 20,556 | 7,912 |
| Own tasks + shared index/file listing + assigned tasks | 10,767 | 423 (one directory) |
| Unrelated latest result | 2,304 | 0 (on-demand only) |
| Observer pack, including selected plan and evidence pointers | — | 2,107 |

Reduction: 61.5%. All 14 indexed actions and the complete T008 plan were retained.
Seven additional output paths were deferred to the existing paginated query,
not deleted. Duplicate task numbers remain distinct action IDs. This is one
real snapshot comparison, not a guaranteed reduction for all conversations.
Fixed rules still form a significant portion; full request size may remain
above the configured budget once tool declarations/history are counted.

## Cancel update versus delete card

For compact pending-change context and on-demand version/plan comparisons, see
[Task modification and versions](task_modification_versions.md).

- Cancel/stop an update retains the task, original deliverable and run history.
- Delete the whole card moves its registered root folder, including the original
  and all runs, to the project recycle area. The task is hidden, not erased from
  audit history, and can be restored. Downstream tasks are not cascade-deleted.
- Canvas and Details use the Task Bundle trash API, including cancelled updates.
  The legacy node-delete endpoint refuses Execution Actions. Chat cancellation
  of a whole task must still trash it when the latest update is already cancelled.
- Active execution must be stopped first; version checks reject stale requests.

## Regression checks

`tests/test_project_task_context_service.py`, `tests/test_task_bundle_service.py`,
`tests/test_observer_context_pack.py`,
the legacy deletion guard in `tests/test_worker_routes.py`, and
`front_archive/tests/taskLifecycle.test.ts` cover shared reads, isolation,
pagination, both Chat transports, cancelled-update deletion and recovery.

2026-09-26 verification: 145 targeted Python tests passed (Observer, shared
context, accounting, task planning/receipts, execution loop, and affected Chat
routes). Backend/runner restarted with no active jobs or Chat Runs; healthz and
frontend HTTP checks passed. The live container produced an 839-token ordinary
Observer pack containing all 14 current actions. Model responses in regression
tests were simulated; this was not a paid/live LLM end-to-end run. The broad
legacy worker-route suite still has unrelated Train/Notebook/retired-protocol
failures, including missing legacy helpers; it is not a clean full-project gate.
