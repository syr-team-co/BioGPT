# Task Units: identity, Task Plan, Run and results

Implemented for MapCore-authoritative projects on `project-awareness`.
The SQL entity remains `task`, with compatible `action_id`/API routes; **Task Unit**
is the domain term. This is not an additional engine or competing data store.

## Model-facing planning

Task Unit has four parts, persisted in the same HiRes authority:

1. **Basic information:** ID/number, name, bound Specialist, stable result root,
   input-derived dependency links.
2. **Task Plan:** this round's steps, inputs/reference paths, expected output paths, server-owned
   version and confirmation. Humans can edit it directly or discuss it with the Specialist.
3. **Run:** pinned Plan, lifecycle status/timestamps, Tool Calls, checkpoint,
   result explanation and failure/interruption reason. Retrying is not a new plan edition.
4. **Results:** Artifact identities/current paths/types, producing Plan/Run,
   evidence-based summaries and real File Service changes (creation, replacement,
   deletion, movement/rename). Manual file changes need no fabricated Run.

`submit_plan` exposes title, specialist_plan, inputs and expected_outputs,
plus optional planned_skills and code_provenance (planned code/document references).
The Specialist identity is server-bound, not freely assigned by the model.
List the main planned deliverables in expected_outputs, relative to the future
task results folder. Keep it short rather than listing every auxiliary file.
Missing historical expected_outputs remain an empty list; no backfill or invented
paths are required. A separate completion_criteria list is not required. Runtime
still checks actual results against the confirmed plan. The backend derives the
instruction from the steps rather than asking the model to repeat it.

Input items in newly saved Plans must be concrete file/folder paths, not prose
such as "T024 results". The same boundary applies to new submissions, edited
Plans and regenerated Plans. Obtain paths from HiRes detail or file inspection;
never synthesize a directory from the task number/title. Project-relative paths
and mounted `/workspace/project_data/...` paths resolve to the same producer.
Raw inputs need no upstream task link; registered future outputs may be planned
before they exist. Start-time input availability checks still apply. Historical
descriptions remain readable but are not guessed into dependency links.

Pre-Run and Post-Run Input use the same read-only tree and artifact preview.
Declared files are grouped by Task Unit; declared input directories expand their
actual contents one level at a time through File Service, on demand (not during
card rendering). File/directory type comes from the filesystem, so a directory
such as `sample.TenX.matrix` and an extensionless file are handled correctly.
Missing, hidden, external or legacy descriptive paths are reported instead of
shown as working links. Browsing adds no inputs, dependencies, or execution.

For an existing Unit, `project_tasks.read_plan` returns the current plan and its
optimistic-lock version (`expected_action_version`); copy that value into the
save call's `expected_target_version`. HiRes entity revision and displayed delivery
version are different counters, not substitutes for this version fence.
`plan_change` accepts a compact Plan for this round:

```json
{
  "plan": {
    "title": "Epithelial inferCNV",
    "specialist_plan": ["Compare thresholds using existing CNV scores and explain sensitivity; preserve the previous analysis."],
    "inputs": ["outputs/T022_example/tables/cnv_scores.csv"],
    "expected_outputs": ["tables/threshold_comparison.csv", "plots/", "report.md"]
  },
  "publication": {"directory": "threshold_sensitivity"}
}
```

This example is illustrative, not an existing project path. Inputs retain their
full project-relative paths or `artifact://` identities; outputs are relative
to the proposed publication directory. The former Operation classification is
not rendered, requested from the model, or stored in new Plans. Legacy values
are accepted on input and stripped on save. New Runs authorize updates within
their Task Unit's result directory; File Service freezes its original file state.
Legacy `publication.replace` hints remain accepted but are not required. Explicit
`publication.remove` paths remain required for retiring files; an absent output
does not mean deletion. Version labels are not file permissions.
A new scope never inherits an old output
checklist or compares its steps to the whole task as added/removed analysis.
Legacy delta/full proposals remain accepted for compatibility.
The server validates ownership/version and saves directly to the current Task
Plan. Plan, dependencies, audit and save receipt commit together. There is no
separate **Review changes / Apply revised plan** step for MapCore. The old proposal
record remains an internal change-history format, already applied in this same
transaction; legacy draft reads/adoption remain compatibility APIs only.
Saving never authorizes execution. The user checks Task Plan and selects **Run**,
which freezes the plan, actual inputs, output scope and destination file state.

If the model replies without actually saving the requested Plan, the same Chat
loop can repair submission using the **currently offered tool schema**. MapCore
repairs use `proposal.plan`, never the retired change-summary/delta protocol.
The latest requested task is kept separate from unrelated historical receipts.
Known JSON verdict wrappers are normalized; an invalid read-only review gets at
most one format repair and never executes a tool. A verified save receipt ends
the turn immediately. Failures include a bounded `task_plan_diagnostic` in the
durable Chat result (cause code, repair count, candidate/verdict trace), including
zero-tool failures, without replacing the last recoverable tool progress.

Chat corrections are server-control messages, never synthetic user messages.
For the JSON transport, a last-position developer message preserves the original
request and current submission stage after the provider moves system messages
into its instruction block. Malformed output and unverified success prose are
kept out of conversation history; actual tool calls/results remain. The stage
persists across necessary reads and argument repairs until a save receipt, a
specific clarification/blocker, or the bounded repair limit. A protocol-only
acknowledgement does not satisfy a request to continue with the next task.

If a save response has unknown effects, Chat first reads the durable MapCore
command receipt using the server-bound Specialist and Chat-turn identity. A
matching current receipt is returned without replaying the command. Missing,
stale, deleted or unavailable receipts stop automatic resubmission and surface
an uncertain outcome. Neither repair nor receipt recovery starts an analysis.

The Specialist decides reuse/rebuild, new outputs and proposed file effects.
Backend code owns identity, paths, concurrency, versions, evidence and approval.
Changing an unfinished task does not increment its delivery version. Changing
a finished task (completed, failed or needs-attention) does; retrying a run alone
does not. Run records/checkpoints and
Tool Call histories remain distinct from delivery versions.

Before the first confirmation, changing Plan inputs changes the provisional edges.
First confirmation freezes the dependency baseline; later plans keep those edges
and add their own current-input edges. Old frozen history is never rewritten.
Human editing uses `POST /api/files/tasks/<id>/plan` and **Save plan**. It updates
the same current Plan as Specialist Chat and does not auto-start or change files.
Editing before a first run retains v1; editing a completed v1 produces v2; further
edits to unexecuted v2 remain v2. Internal SQL/optimistic-lock revisions still
advance to reject stale and competing edits, independently of displayed editions.
Paused edits validate first, request release of that exact paused Runtime, then
wait for verified exit outside the SQL transaction. The prior contract, Tool Call
history, checkpoint and files remain; a new Run needs the user's Run action. A
concurrent resume or unverified exit blocks the edit instead of changing live work.

`GET /api/files/tasks/<id>/unit` and `query_project_map(view=task_unit, entity_id=...)`
provide the four-part read model. Artifact and file-change pages are bounded and
loaded only on demand; full traces stay on the Run endpoint. Current Run status
overrides cached card fields. The retained summary is explicitly scoped to the
latest successful Run, not a fabricated cumulative conclusion.

## Result placement and publication

### Task Card presentation

Before execution, show Task name, bound Specialist, this round's Task plan,
Input, Expected Output, planned Skills and Reference. Version stays in the existing card header.
Do not render legacy Change note or Completion criteria panels.
Expected Output stays visible even when the list is empty. It displays declared
paths only, grouped/folded when needed; it does not scan directories or offer file
previews before execution. Post-Run Output continues to show actual artifacts.
Input paths remain persisted for dependency resolution and execution approval.
Canvas Input is folded to a source count; full task details group paths into
expandable folders and allow file previews. Keep the Input heading when empty.
Show legacy descriptions as text, not invented file paths or dependency links.

Selecting a canvas task highlights its direct recorded map links: blue moving
chevrons point from input-source tasks into it, and teal chevrons point from it
to direct consumers. Other links fade. The legend counts linked tasks, not files.
Clear the highlight or click the canvas background to restore the normal map.
This is read-only navigation, not execution activity or new dependency inference;
the existing version/baseline link rules remain unchanged. Reduced-motion users
retain colored, static arrowheads without the moving chevrons.

After execution, show the executed Plan's name/version, Run status and Summary,
Run Input, Artifact Output, FileChanges scoped to that Run, Skills and Ref. Skills
and Ref are separate intersections of the executed Plan's declarations and
successful tool-read receipts. Planned resources alone do not prove actual use.
Both headings remain visible with an explicit empty state when evidence is absent.
The run-specific output listing follows registered Artifact locations, including
File Service moves/backups, without mixing earlier runs or unregistered files.
Missing historical fields stay missing; this does not migrate or rerun old work.

- New compact plans and adopted scoped/delta proposals use `result_layout=task_unit`.
- The Task Unit root stays fixed. Additions can choose a named subfolder.
- A Run writes only its private `<unit>/.work/p<plan>/a<attempt>` directory.
- Task Agents finish through the execution-only `finish_task` tool, supplying
  actual findings, limitations and deliverable file/folder paths after reading
  and checking results. Prose/`final` replies alone do not finish a Task Run.
- File Service verifies nonempty regular files in this exact Run's frozen
  working directory. Missing, unsafe, prior-run or omitted confirmed outputs
  return an explanation to the **same** tool loop; existing tool results remain
  in context and successful operations are not replayed by the backend.
- Completion folders expand recursively into their nonempty regular files;
  overlapping folder/file submissions are deduplicated before hashing. A verified
  child file also satisfies a confirmed parent-folder output. Bare Run-relative
  folders (`tables`), project-relative paths and exact Run absolute paths use the
  same scope checks. Empty folders/files cannot prove completion; hidden/control
  entries, symlinks, hard links and other Runs' paths remain rejected. Receipts
  and publication contain only the actual verified files, never folder artifacts,
  with at most 1000 expanded files. Empty incidental files in a submitted folder
  are not published; an explicitly requested empty file is still rejected.
- Completion correction is bounded (three rejected end attempts, within the
  existing 50-step limit). `finish_task(status=blocked)` records a concrete
  obstacle immediately; Pause/Stop, network failures and step limits retain
  their existing controls and checkpoints. Normal Chat/Manage is unchanged.
- File Service registers staged evidence and rechecks its bytes against the
  server-verified completion receipt. New Runs do not invoke a second LLM Review:
  the Task Agent's result summary is persisted with the verified artifact links.
  Confirmation freezes `publication_check_policy: files-only-v1` for standard,
  lean and source-first Runs. Explicit JSON delivery formats remain checked.
  This proves output provenance/content, not independent scientific validity
  or human acceptance. Historical Runs keep their older review/recovery path.
- Only successful completion verification permits stable publication. The
  confirmed output scope governs replacements; `finish_task` does not expand it.
- A new Run can replace same-named ordinary files within its confirmed result
  directory without a model-supplied whitelist. Start records file stat tokens
  (including inode, size, mtime and ctime), excluding working/history/control
  files and other tasks' files. It does not hash every large object. File Service
  hashes only affected destinations and checks their frozen tokens before writing.
- Newly created, edited or removed destinations after Start block publication.
  Symlinks, raw project inputs, other Task Units, `runs/`, `revisions/` and control
  files remain protected. `publication.remove` still names exact Unit-relative
  files for retirement. Older frozen contracts retain their original permissions.
- Removing a plan's expected-output declaration **does not delete a file**.
- Old bytes go to
  `<unit>/revisions/before_<run-id>/...` before a replacement/removal. Unrelated
  files are untouched. Large objects are renamed, not blindly recopied.

Publication has a durable File Service operation and path lease. It verifies all
destinations before changes, uses no-clobber renames, verifies bytes afterward,
and commits artifact locations/current results together. A crash retains its
lease; File Service recovers the journal without rerunning computation or asking
the model again. Unexpected external edits stop recovery rather than overwrite
them. Filesystem changes span multiple renames, not a single cross-file atomic
transaction; consumers must respect File Service leases during publication.

A pre-publication failure records `publication_status=blocked` with the concrete
publication error while retaining the verified Task Agent conclusion and outputs.
It does not pretend computation failed or retry analysis. A trusted human adapter
can read `GET /api/files/tasks/<id>/runs/<run>/publication-recovery` and POST its
current `approval_hash` to requeue only publication. File Service verifies staged
bytes and the exact current targets, records a separate recovery authorization,
and leaves the original execution contract unchanged. This also recovers old
contracts missing replacement permissions. Stale previews, changed evidence,
discarded results or an advanced task are rejected. Existing partial publication
journals resume their exact operations rather than gaining new permissions.

History keeps artifact identities and locates replaced results in backups.
Historical result views use exact evidence files, never browse the new live root
as though it were the old version. Failed/rejected runs retain working files and
checkpoints but do not change current results. Reports should use relative links,
and scripts should derive paths from their own location for portable publication.

## Ownership and interface

- **MapCore** stores the Task Unit, proposals, immutable plans/contracts and Runs.
- **Specialist / Session** exposes compact typed tools and persists conversation.
- **Runtime** executes the frozen contract in isolation and records Tool Calls.
- **File Service** publishes/backs up files and updates artifact locations.
- **Observer / Awareness** records proposal vs. applied vs. published changes;
  the usual bounded outline/notices inform Chat, with detail available by query.
- **Frontend** keeps one card per Unit, with Pre-Run, Running and Post-Run views.
  Running includes pause and interruption; commands/results/agent decisions are
  shown only in the lower Tool Calls panel. Current outputs follow Artifact
  locations; switching versions reads the latest retained Run for that edition
  without changing the current Plan or executing anything.

No existing project outputs are bulk migrated. Existing full-plan tasks retain
their old layout until an explicit scoped/delta proposal is adopted; historical runs
stay compatible. Unmarked legacy-authority projects keep their existing workflow.
Publication recovery is supported as a journaled operation; whole-publication
one-click undo is not advertised. Recover individual files from the recorded
backup through a newly reviewed file change.

## Verification

The canvas and task details share the same three-phase display rules:
before execution shows Task Plan, Input, planned Skills and Reference; during
execution shows Current status and the frozen Plan/resources, not Tool Calls;
afterward shows success/failure, the actual result explanation, Run input,
browsable Artifact outputs, FileChanges, used Skills and used Ref. Transport success
and file counts are not scientific conclusions. Runtime activity uses a bounded
SQL preview sent through the MapCore stream independently of map revisions;
it does not call an LLM, retrieve complete traces, or mutate project state.

Tests cover concise/delta schemas, inherited fields and authority/path rejection,
stable add-on publication, overwrite/delete backups, missing/unapproved collisions,
failed review, crash recovery, historical evidence, native/JSON real Docker Tool
Calls, SQL receipts, and existing legacy MapCore lifecycles. These tests do not
start a real scientific analysis or call a live model provider.

Historical Run reads never inherit the current card's resume pointer or results.
Native Runs use their pinned contract; imported Runs without those fields retain
their recorded facts rather than fabricating a continuation relationship.

## Card actions and backend effects

| Phase | Card actions | Backend effects |
| --- | --- | --- |
| Pre-Run | Run, Edit, Regenerate, Reject plan | Run verifies inputs, freezes the Plan and creates a Run. Edit saves the current Plan without execution; Regenerate uses the original Specialist Chat. Reject plan withdraws the pending Plan and returns to an earlier retained result. |
| Running | Pause, Cancel run; Continue when paused; Resume when interrupted | Pause/Continue preserve the same Run. Resume creates and immediately starts a continuation Run from the checkpoint. Cancel run waits for verified process exit, discards only this Run's owned outputs and returns to the same Plan. No Plan-version increase. |
| Post-Run | Update, Reject results, Switch version, Delete entire task | Update uses Specialist Chat to save a new Plan without starting. Reject results withdraws this edition's results and returns to this same Plan. Version switching is read-only. Whole-task deletion moves all editions/results to recoverable trash. |

Post-Run failures do not offer Resume or Rerun: reject the results to run the same
Plan again, or Update to request new work. A tool-step limit is an interruption,
not a failed analysis, and therefore retains the Running-phase Resume control.

- **Pause / Continue** control the same Run. While awaiting a model, cancellation
  closes the request transport when available and fences all late responses.
  Continue asks the model again using the same completed Tool Call receipts; it
  does not replay those tools or increase the Plan version. This is local
  cancellation, not a guarantee that the provider stops remote generation/billing.
- During a foreground tool, Pause waits for that tool's safe completion boundary;
  the card remains **Pausing**, with an explicit waiting-for-tool status. Only the
  Runtime can acknowledge **Paused**. **Cancel run** is available while queued,
  running, paused or interrupted. It is not whole-task deletion: File Service
  archives only current-run output effects after Runtime exit, preserves prior
  valid deliveries and execution audit, and clears the Run pointer to the same
  adopted Plan. Durable cancellation requests and file journals survive restart.
  Package/environment changes are retained, not treated as task outputs. Existing
  low-level stop/release APIs retain their non-deleting administrative semantics.
- **Reject results** uses File Service's journaled `discard_results` operation.
  It archives the current edition's owned results, reverses its publication effects
  using verified backups, and hides its attempts from normal version selection.
  Audit and Tool Call evidence remain. The card returns to the exact same Plan
  and edition with **Run**, without falling back to an earlier edition, silently
  changing the Plan, requiring another review, or automatically executing.
  Earlier results may be restored on disk as part of rollback; they do not replace
  the rejected edition's editable Plan. Resume cannot reuse a rejected checkpoint.
- A durable file journal fences affected paths and resumes interrupted discard
  operations without rerunning analysis. Changed bytes, active consumers, newer
  task state, or unprovable legacy shared-folder ownership block cleanup. Prior
  versions and unrelated files are never deleted to make a cleanup succeed.
- **Delete entire task** remains the distinct whole-folder trash/restore action.
  Never use it as Stop. Queued starts stopped before launch remain visible as
  Interrupted with `execution_status=not_started`.
- **Reject plan** withdraws the current awaiting Plan and selects the latest
  retained Run result. No model is called and no earlier result files are deleted.
  An unfinished Run must first be discarded. A first Plan with no earlier result
  has nothing to return to, so Reject plan is disabled for that first Plan.
- **Switch version** shows the latest retained Run per other edition, only on
  Post-Run cards. Historical views are read-only. Existing low-level discard-run,
  discard-version and historical-run deletion APIs remain compatibility paths;
  they are not additional actions on the redesigned cards.
