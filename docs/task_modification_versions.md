# Task modification: compact proposals, version records and Observer context

Implemented 2026-09-27. This extends existing Specialist, Session, File Service
and Observer responsibilities; it does not introduce another engine or model.

## One conversation, three proposal fields

The original Specialist Chat submits `project_tasks` with `operation=plan_change`
(or `regenerate_plan` for an unexecuted task), the exact task/version, and:

```json
{
  "change_summary": "Use ggsci colors; retain annotations and statistics.",
  "execution_strategy": "reuse",
  "plan": {
    "title": "...",
    "instruction": "...",
    "specialist_plan": ["..."],
    "inputs": ["..."],
    "expected_outputs": ["..."],
    "completion_criteria": ["..."]
  }
}
```

The plan still carries the existing skill/reference-code and resource fields
where applicable. `reuse` means modify using existing results/checkpoints;
`rebuild` means start the analysis afresh. The server derives execution intent,
run identity, output directory and delivery edition. The model no longer has
to fill scale/reuse/recompute/add/replace/delete checklists. Both native tool
calling and the JSON tool transport use the same schema and handler.

Saving a draft is not adopting it. Adopting it is not starting execution. Only
a persisted tool receipt allows Chat to claim the draft was saved. Concurrent
task/plan/run changes invalidate adoption; an actively running task must first
be paused. Existing execution and human milestone acceptance guards remain.

## Responsibilities and storage

| Component | Responsibility |
| --- | --- |
| Specialist System | Discuss changes, produce a brief explanation and complete executable plan in the original Chat. |
| Session Engine | Bind task and version, enforce approval and execution state, retain isolated execution attempts. |
| File Service / Task Bundle | Store draft/base plan/full deterministic plan diff, plan editions, run receipts and artifact locations. |
| Observer Engine | Link minimal change events to task/run/proposal IDs; supply compact current facts and on-demand version queries. |
| Runtime Engine | Run approved tools; not responsible for deciding or adopting the modification. |

Drafts remain in the task's trusted control metadata, not editable result files.
Existing run receipts keep full plans; this change adds no second version store.
Plan differences compare fields deterministically. Expected-output root/run
prefixes are normalized. Input identity is not silently rewritten. A removed
expected output is a planning difference, not permission to delete old files.
Actual file-operation audit stays in File Service; execution/result evidence
stays in the existing execution lifecycle.

Observer records idempotent `task.bundle.change_proposed`, `change_superseded`,
`change_discarded`, `change_invalidated` and `change_adopted` events. They contain
actor, Chat/proposal/base run/version/hash, short scope/strategy and changed
field names, not another copy of every plan or tool output. Adoption links the
new execution run and delivery edition; the plan's assessment retains the
proposal ID in existing execution events. Stale reads do not write audit data;
a rejected attempt to adopt a stale draft records invalidation once.

## Context and read-only version tools

Ordinary Chat gets a short current-version/pending-change hint in the existing
bounded Observer context pack. A draft is explicitly marked unexecuted; a
retained completed earlier edition is distinct from the current pending run.
The pack does not inject every historical plan or result report.

`query_project_tasks` is project-bound and read-only in Chat and execution loops:

- `view=versions`, exact `query=action_id` or unique task number: five brief run
  records per page, plus the pending proposal reference.
- `view=version_plan`, exact `execution_run_id`: lossless serialized plan chunks
  of 4,500 characters. Collect all `plan_json_chunk` pages before treating it as
  a complete plan. Omitting the run ID selects the current plan.
- `view=version_diff`, two exact run IDs (`execution_run_id` then
  `compare_execution_run_id`): three changed fields per page, before/after
  previews bounded to 600 characters and explicit truncation/count metadata.
  Full values remain available through `version_plan`.

Use returned `next_offset` unchanged. Task ambiguity, cross-task run IDs and
traversal are rejected. Queries do not invoke an LLM, repair graphs, scan output
trees or change files. Execution `completed` does not mean independently
verified scientific correctness or the user's Project Map acceptance.

## Frontend and compatibility

The proposal view initially shows only **修改说明** and **执行方式**. **查看规划变化**
and **查看完整规划与文件清单** are collapsed. Adoption still requires a separate
Start action. Cards use the same brief assessment; the history selector is
called **版本与结果**, with change summaries for the selected record.

Old scale/reuse/add/etc. drafts are translated in memory for display and remain
adoptable if their original base is valid. Reading does not rewrite their files
or hashes. Historical results are preserved. Before task completion, revisions
and retries stay in the current delivery edition; modifying a completed plan
creates a new edition. An unchanged rerun is an execution attempt, not a new
edition. Internal execution IDs remain available without dominating the UI.

Tests cover compact and legacy contracts, no-execution on draft/adoption,
idempotent events, stale-base rejection, read-only/paged version retrieval,
cross-task isolation and compact collapsed frontend rendering.

## Historical Chat receipt recovery

`read_chat_progress` preserves the original historical receipt but adds fresh
`current_plan_states` from trusted task/draft metadata. Context injection and
final-answer validation use the same live lookup. A previously successful save
does not mean its draft is still ready: discarded/stale/superseded/deleted/missing
and already-adopted records remain distinct. A newer current draft is identified
so recovery does not blindly duplicate it. Reads do not restore or adopt drafts,
repair task graphs, migrate metadata, or execute analysis. New recovery records
keep small identity pointers; old nested read pointers are followed with a
bounded depth and cycle guard, within the same conversation scope.

For a renewed change request, the existing final-answer reviewer can route back
to the SAME Specialist loop to read the current plan and submit a new proposal.
An incorrect answer can also be revised without forcing any submission (status
questions and cancellations are not authority to recreate a draft). Corrective
rounds are bounded to two, and successful new saves still terminate immediately.
No extra model is added to the existing review path; status enrichment is code.
The typed `project_tasks read_plan` response retains the complete plan as valid
JSON instead of using the generic 4,000-character tool-result truncation.

A guard/submission failure is recorded as tool-progress `needs_attention`, not
`paused`. Only actual tool-loop interruption/budget exhaustion uses pause copy.
Read-only receipts do not claim a file write or newly saved draft. The outer
Chat Run may be `completed` when response delivery finished; this transport
status is not an assertion of task completion or successful draft submission.

## Execution continuation

The card's Resume/Rerun operation unwraps `data.execution_session` from Prepare,
selects the exact action, then immediately confirms its returned version/hash.
One click authorizes this unchanged-plan continuation; draft modifications still
require explicit adoption and Start. Duplicate in-flight clicks are ignored.

Tool Calls show the resume ancestry oldest-first, with distinct continuation
labels and continuous display numbering. Original run-local call IDs/sequences
and receipts remain unchanged. Rerun and revision do not mix earlier editions
into their timeline. Historical receipts load once per selected run, not on every
poll; stale responses cannot leak across project/task selection.

File Service creates a deterministic, bounded continuation context from trusted
receipts: compact call ledger, latest result excerpts, termination reason, and
stat-only checks of expected/recorded outputs. No extra LLM or recursive project
scan is used. File existence/tool success is not verified task completion. The
Specialist must inspect uncertain effects, reuse valid artifacts without rerunning
successful analysis, and complete remaining validation/answers. Only required
artifacts may be copied to the new run directory, never platform metadata or the
whole task root. Earlier runs stay read-only and separately inspectable.
