# MapCore Architecture

Branch: `project-awareness`. Deployment: 2026-10-02.

## Status

The five cutover areas are implemented: task/file lifecycle, native Runtime,
live Chat/Awareness, frontend/read models, and verified migration/recovery.
Bladder_scRNA (`prj_56f75ace09a8a9fa`) was activated after stopping application
writers and backing up metadata. Backend, runner and frontend were restarted
with PostgreSQL. Activation head: 1215.

Activation is **per project**. Unmarked projects retain legacy authority; staging
an import does not switch authority. Automatic new-project activation is not
implied. Marked projects fail closed if SQL is unavailable, never fall back.

Docker processes, files, SQL, HTTP adapters and browser views were tested.
Model/reviewer responses in automated Runtime tests are controlled test doubles.
No new biological analysis or live-provider conversation was run during deployment.

## Ownership

The object-centered task domain is now called **Task Unit**. See
[Task Unit planning and publication](task_units.md) for the concise/delta tools,
stable result folders, isolated Runs and recoverable File Service publication.

Project Map HiRes is the central structured project model, not the canvas:

- Project/Specialist goals, aims, focus, evidence claims and human acceptance.
- Task identities, draft/adopted plans, versions and input dependencies.
- Frozen execution contracts, runs, checkpoints and Tool Call receipts.
- Artifact identity, producer task/run, current location and availability.

Project Awareness is separate. It owns committed changes and Chat cursor
delivery. Its Observer constructs **Project Map LowRes**, the receiving
Specialist's goals/aims and a **separate changes notice** using bounded SQL/code,
without another LLM request.

| Component | Responsibility |
| --- | --- |
| Specialist System | Identity, profiles, skills, tools and environments |
| Gateway / Binding | Bind project, Specialist, Chat Session and request |
| Session Engine | Conversation, compaction, Chat Runs and durable context delivery |
| Runtime Engine | Tools/processes against a frozen, human-confirmed contract |
| File Service | Filesystem verification, recoverable changes and reconciliation |
| Frontend | Canvas, cards, goals, files and trace views of the same map |

Task Bundle and Task Update are domain operations/read models, not additional
project authorities. Large files stay on disk. Portable task_card.json files are
inert snapshots: editing them cannot authorize execution or prove success.
Raw conversation and Specialist profiles are not duplicated project maps.

## SQL and changes

SQLAlchemy Core uses PostgreSQL JSONB and indexed identity/revision/owner/status
columns. SQLite is only an isolated-test backend, never a production fallback.

| Table | Purpose |
| --- | --- |
| mapcore_projects | Identity, authority, committed head and migration receipt |
| mapcore_entities / mapcore_entity_versions | Current records and immutable revisions |
| mapcore_dependencies | Producer/consumer, artifact/run and v1 baseline links |
| project_changes | Ordered changes, actual diffs and detail references |
| chat_project_cursors | Project + Chat Session + context-generation cursor |
| session_project_contexts | Retained envelopes and delivery receipts |
| mapcore_command_receipts | Whole-command idempotency |
| mapcore_task_counters | New numbering with historical numbers reserved |
| mapcore_execution_dispatches | Private Runtime claims, slots and launch identity |
| mapcore_execution_tool_calls | Ordered bounded per-run commands/results |

Commands validate lifecycle/authority before acquiring the project-row lock.
Entity revisions, dependencies, changes and command receipts commit atomically.
Sequence allocation uses that lock, so a lower sequence cannot commit after a
cursor passes it. No model call, Docker launch, hashing or move holds this lock.

Events are code-defined; diffs use actual before/after state. A saved proposal is
not an adopted plan. Process exit, evidence review and human acceptance are
distinct. Heartbeats/private credentials are not project changes or LLM context.

## Planning, goals and acceptance

Task commands create plans, submit Specialist proposals and support human
adoption/discard. Durable receipts make exact retries idempotent; stale versions
cannot overwrite concurrent work. Submission does not launch Runtime or create
result files. Adoption changes the plan/input links, removes previous
authorization and waits for Start.

Unfinished edits retain the delivery edition. Completed-task changes reserve
revisions/vN; no-op proposals do not bump versions. The v1 dependency baseline
remains while later additional inputs can change. Stable artifact/producer
identities resolve paths; ambiguous/unavailable inputs stay unresolved.

Goals and individual aims are normalized HiRes records. AI updates append/refine
unfinished aims and focus, preserving accepted aims and an existing direction.
There is no batch-completion prerequisite. Humans can edit overall direction
with scope-version checks.

A completion request must cite available artifacts from reviewed successful runs
and explain how they satisfy the aim. Code validates provenance/freshness, not
scientific meaning. Valid claims await separate human acceptance/rejection.
The browser uses a one-use capability bound to the exact aim/evidence; the model
has no acceptance tool. Imported text cannot manufacture evidence or new review.

## Runtime

The native runner consumes durable SQL dispatches. Confirmation pins plan,
inputs, edition, output directory and optional checkpoint by hash/version.

- Per-Specialist-instance slots allow parallel tasks. Private ownership and host
  locks prevent duplicate launches of the same dispatch.
- The existing Agent loop executes real native/JSON tools in Docker using LowRes
  plus the frozen contract. Execution has **no Chat cursor**.
- Ordered receipts/checkpoints survive continuation. Recent bounded excerpts
  explain the checkpoint; complete prior traces remain queryable.
- Pause is pending until a safe Tool Call boundary acknowledges it. Paused runs
  keep their slot and file leases. Resume continues; Stop checks real process
  exit and never deletes the task or results.
- Exact run-bound process groups and durable stop markers prevent late launches
  and avoid terminating sibling tasks.
- Launch phases are durable. Unknown outcomes are stopped/reconciled and become
  interrupted, not blindly replayed; exited runs can finish publication.
- Input revisions are checked at dispatch and new Tool Call boundaries. Managed
  file operations share path leases.
- Successful process exit enters file verification. New confirmed Runs use
  `publication_check_policy: files-only-v1`: File Service verifies actual bytes,
  producer identities and any declared answer format, without an additional LLM
  review. Completion requires evidence and a real conclusion; incomplete or
  changed-file deliveries become needs_attention. This does not validate
  scientific correctness. Historical review verdicts are kept unchanged.
- Evidence review is an internal Running step, not a separate task-card phase.
  Selecting a card opens its Run's Tool Calls even after the process has exited.
  Ordinary file watchers exclude protected `.work` paths; Runtime verification
  handles staged artifacts. Recovery can restore unavailable evidence only by
  matching the original digest. A review/publication rejection preserves files
  and ends with needs_attention instead of endlessly retrying the same failure.
- Reviewed conclusions are projected into the owning Chat from SQL with stable
  message IDs and clear-history cutoffs, not copied into another result store.

First v1 output is directly under the task root; later attempts use runs/NNN
inside that edition. Changes after completion use revisions/vN. Old contracts
and outputs remain historical evidence.

## Awareness and Chat

Cursor key: (project_id, chat_session_id, context_generation). Two conversations
with one Specialist have independent cursors. Reset creates a new generation.
Execution and Manage Specialist do not subscribe to the project feed.

1. Observer prepares a consistent baseline or bounded change batch at a committed
   head, retaining the same batch ID/watermark for retries.
2. Session durably retains the envelope and acknowledges that delivery atomically.
   The actual model request includes the retained text after normal compaction.
3. Failure/abort before a durable reply replays the notice next turn. Delivery
   does not prove the model understood it or the user accepted a goal.
4. New results/removals/input changes cross Specialist boundaries. Same-Specialist
   executions are not suppressed without a specific already-retained receipt.

Reads/tools do not acknowledge cursors. Overflow is paged without skipping;
retention gaps request a fresh baseline. No pruning job is enabled.

LowRes includes compact shared tasks/dependencies, counts and own goals/aims.
Full plans/results/transcripts are queried on demand. query_project_map supports
outline, search, detail, versions, dependencies, artifacts, goals and changes.
project_files offers bounded reads/listing; planning/goals/file-change tools use
domain commands, not SQL or model-provided identities. Both provider transports
use server-bound project/Specialist identity. Duplicate legacy context and old
automatic map writes are skipped.

### Specialist configuration scope

Project Chat and Task Agent load AGENTS.md, SOUL.md, TOOLS.md, MEMORY.md,
USER.md and IDENTITY.md from the bound project's Specialist workspace, alongside
that instance's Skill catalog. A shared read-only loader validates the project,
instance and worker binding. Missing files do not fall back to library files;
an unavailable or mismatched instance fails closed. SOUL.md takes precedence
over the persona metadata copied when the instance was created.

Each Chat turn or new Task Agent invocation captures a bounded configuration
snapshot. Edits apply on the next turn/invocation, not in the middle of a running
tool loop; transport fallback reuses the same snapshot. Tools may explicitly
read updated files, but workspace instructions never override a confirmed Plan
or runtime write boundaries. Execution does not gain Chat history or a Chat
awareness cursor from this configuration change.

Manage Specialist still uses the reusable library Profile. Project workspace
edits neither overwrite that Profile nor affect other projects. Publishing as
a new Specialist, overwriting the library, or syncing an instance from the
library remains an explicit operation. Building project prompts never invokes
the legacy library environment inspection/persistence path.

## File Service and task lifecycle

Move/rename, trash/restore, whole-task relocation/recycle and task merge use SQL
operation journals. Merge preserves source lineage and artifact producers, moves
source bytes beneath target merged/Txxx, and tombstones the source card. It does
not flatten conflicting filenames or rewrite historical contracts.

1. Proposal freezes task versions and a bounded SHA-256 manifest; no bytes move.
2. Human approval checks exact preview/version and reserves paths.
3. Trusted runner rechecks files and performs the move outside SQL, then verifies
   destination and atomically commits current locations and the receipt.
4. Recovery recognizes the exact source/destination manifest and completes once.
   Unexpected content remains recovery_required, never a destructive guessed
   rollback. A blocked journal cannot starve other ready operations.

Linux prefers renameat2(RENAME_NOREPLACE). DrvFS uses an exclusive empty directory
reservation or a no-clobber hardlink/unlink for regular files if unsupported.
Populated destinations are never overwritten; no cross-filesystem copy fallback.
Intermediate fallback crashes fail closed for review.

Active/paused/uncertain runs lease inputs/outputs. Old contracts retain original
paths, while stable IDs/aliases resolve current locations for new previews.
Trash is recoverable; incompatible post-delete mutations block restoration.

Automatic reconciliation checks bounded batches (40 artifacts/60 seconds), uses
stat fast paths and hashes changed/missing evidence. It marks evidence unavailable
and emits changes. It does not guess an external move destination. SQL leases
cannot prevent arbitrary external applications changing files.

## Frontend and compatibility

Workspace, canvas, goals, actions, run histories, task catalog, file approvals and
file history use SQL projections for activated projects. Reads do not repair the
task graph. Opening a workspace no longer recursively scans results to build an
old profile. Layout saves cannot change tasks/goals; dedicated Team commands
validate membership. Canvas/history summaries omit large tool transcripts.

The .biolab/mapcore/binding.json locator must match SQL identity/path/authority.
Staging/corrupt/unavailable storage fails closed. Old Observer/Session/Task Bundle
business writers are fenced.

Deliberately retired surfaces: legacy portable-card import, direct portable-plan
PATCH, generic flatten-folder merge and standalone legacy per-run/version delete.
Use native planning/proposals, whole-task trash/restore and task merge.
The native Task Files UI hides legacy Import. Unmarked projects retain old paths.

The app remains local/single-user. Origin/cookie/one-use review checks are not
multi-user authentication. In-memory capability tokens require shared storage
before multi-backend deployment.

## Migration, deployment and rollback

Migration preserves IDs, versions, statuses, numbering, dependencies and legacy
comparison records; portable file statuses cannot forge completion. Raw Chat
and old ledgers are retained, not deleted or presented as new executions.

Offline cutover backs up metadata, rejects conflicts/source changes, compares
records, verifies artifact locations, sets a transition fence, then switches SQL
authority and marker. Interrupted transitions can resume.

Bladder_scRNA imported **838 entities** and 148 dependency rows. Activation checked
377 recorded artifact locations; migration-source fingerprints stayed unchanged.
The SQL archive restore rehearsal recovered **838 entities** in an isolated DB.

Private PostgreSQL 16 has **no host-published port**. Deployment configuration is
ignored at instance/mapcore/deploy.env; never print or commit credentials.
start.sh/start.ps1 load the Compose overlay when this configuration exists.
Dockerfile.mapcore pins the previously deployed backend and adds SQLAlchemy/
psycopg, preserving installed runtime dependencies. Full builds use requirements.

From WSL at the repository root:

```sh
.venv/bin/python -m scripts.mapcore_deployment configure
.venv/bin/python -m scripts.mapcore_deployment build
.venv/bin/python -m scripts.mapcore_deployment compose up -d mapcore-db
.venv/bin/python -m scripts.mapcore_deployment backup
```

Activation is offline administration, never an ordinary UI read. Stop all writers
first, configure MAPCORE_DATABASE_URL in the command environment, then:

```sh
python -m scripts.migrate_mapcore --project /app/files/PROJECT --activate --initialize --offline-confirmed
```

Metadata backups: .biolab/mapcore/backups/. SQL backups: instance/mapcore/backups/.
Backup parses the archive, restores it to an owned disposable database, verifies
entity counts and drops only that test database.

Before post-activation changes, --rollback --offline-confirmed can verify sources
and restore legacy authority. Afterwards it refuses: use compatible MapCore code
with the same SQL DB, or coordinated export/restore. **Never flip the marker to
roll back new data.** Stop all writers during any database restore.

## Verification

Executed: 191 PostgreSQL tests passed (2 opt-in Docker tests skipped in that
run); 346 combined MapCore/selected legacy regressions passed with Docker tests
enabled. A subsequently added roster-based UI-poll regression also passed.
Coverage includes concurrency/transactions/cursor/Runtime/file tests;
read-only real migration comparison and idempotency; native read-model loading;
opt-in Docker native/JSON tool/process isolation checks; frontend typecheck and
live Workspace/canvas/Chat checks; actual isolated SQL backup restoration.

```sh
python -m pytest -p no:cacheprovider tests/test_mapcore_*.py
python -m scripts.verify_mapcore_postgres --project files/Bladder_scRNA
MAPCORE_DOCKER_E2E=1 python -m pytest tests/test_mapcore_docker_e2e.py
cd front_archive && npm run typecheck
```

The PostgreSQL verifier uses a uniquely labelled disposable container and checks
ownership before cleanup. It does not stop live services or mutate source files.
Controlled model responses are not live-provider E2E. The unrelated full legacy
suite is not claimed clean; retired Train/Notebook/protocol tests have known
separate failures.
