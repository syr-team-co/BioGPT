# Lightweight Project Chat tools

Project Chat now separates ordinary result inspection/file organization from
formal scientific execution. It uses existing Specialist/Gateway/Observer
boundaries; no new task engine or second Specialist is introduced.

## Direct tool loop

`query_project_tasks` locates cross-Specialist output paths. `project_files`
lists and reads UTF-8 files, creates small text summaries/folders, copies results,
and requests approval for moving, overwriting or recycling files. `quick_exec`
performs bounded read-only Python/R/shell inspection. Every result returns to the
same Chat loop; the Specialist reads actual outputs before giving conclusions.
The loop permits 12 tool rounds (at most 24 calls including native batches), plus
one reserved tool-free summary. At exhaustion, the same Specialist reports actual
outputs and unfinished checks. If that final model request fails, a factual
receipt-based handoff still lists created files; exhaustion is never success.
Identical rejected/failed calls are not re-executed within the turn.

## Session recovery

Before each tool call and immediately after its return, Session stores a bounded
receipt under `.biolab/session_engine/chat_tool_progress/<scope hash>/`. A tiny
latest pointer avoids scanning whole chat histories. Scope includes the bound
project and roster/worker conversation; other Specialists cannot read it through
the recovery tool. Read content and pagination offsets remain retrievable through
`read_chat_progress`; new turns receive the compact receipt index, not an entire
second chat history. Writes retain their hash/preview, not another full document.
Greetings do not erase recovery state. An interrupted call with no return has
unknown effects, requiring inspection before retry. Historical receipts are not
proof files stayed unchanged and never confer execution or acceptance authority.
Pre-upgrade turns can recover their existing file-operation paths/receipts; old
read content that was never stored must be read again. No project data migration
or automatic scientific rerun is performed.

No task card is created by the file/inspection tools. A new formal plan is submitted
through the typed `submit_plan` tool (native and JSON transports share its schema).
Session validates and saves the plan; the UI automatically projects that same plan
as a confirmation card. Hidden `execution_action` text is no longer a write path.
Submission does not confirm, dispatch, run analysis or hand work to a different AI.
The server owns identity, status, dependencies and output roots. Chat-turn-scoped
submission receipts are committed with the Session action: retries return the same
task, conflicting second plans are rejected, and deleted tasks are not resurrected.
Projection is published immediately, even if the subsequent model answer fails.
Existing-task changes still use `project_tasks.plan_change` / `regenerate_plan`.
These operations now accept the current Chat Specialist's complete typed proposal
(scope classification, reuse/recompute/add/replace/delete and revised plan); they
do not invoke a second AI session. `read_plan` retrieves the complete current plan.
The Modify/Regenerate buttons open the assigned Specialist's ordinary Chat with an
explicit task/version context and a prefilled message. Nothing is sent until the
user presses Send. That conversation uses normal history and Stop.
Selected-task planning exposes only evidence reads and proposal submission; writes,
execution, new-task submission and other-task mutation are rejected server-side.
The original task remains unchanged until the user adopts the draft on its card,
and execution still requires Start. Closing the preview does not discard a draft.
Newer proposals supersede earlier drafts; stale versions cannot be accepted.
Legacy planning POST requests also dispatch a visible ordinary Chat turn; historical
planning receipts remain readable, but the separate JSON-only AI planner is removed.

### Task-plan success claims require actual receipts

Chat no longer publishes an unchecked final answer that says a nonexistent plan
was saved. Current-turn `submit_plan` / change-proposal receipts produce the
authoritative save notice (task number/status from the server, never from prose).
Existing structured Project Map/Flow review data still goes through its own
validators. Without a successful receipt, a small read-only model check compares
the latest request, candidate answer and current-turn receipts; it has no tools
and cannot create tasks. No regex or keyword routing decides user intent.
If an authorized formal plan was omitted, the SAME Specialist tool loop gets at
most two corrective rounds to submit it. Greetings, questions, explanations,
discussion-only requests and lightweight file work do not force new cards.
Malformed/unavailable checks or repeated non-submission fail closed with an
honest unsaved/unchecked message. Historical receipts are not fresh success.
Candidate prose is buffered before display, so false success cannot leak through
native streaming. Stop still cancels model work, including the check. This adds
one small model check for answers without saved-plan receipts; successful plan
notices need no extra check. Neither check nor submission confirms/dispatches
analysis. Tests: `test_chat_plan_receipt_guard.py`.

Successful plan/proposal submission now ends the turn immediately with that
receipt, without another model-generated final answer. Optional
`project_map_review` / `project_flow_delta` travel in the submission arguments
and still use the existing Observer validators; they grant no completion or
approval authority. Submission projects the card once; Chat completion only
retries projection if that step failed. Response summaries don't recompute
every historical action's dependencies.

The JSON transport catalogue is compact and the last system instruction
requires ONE tool call followed by a real result. If a provider concatenates
complete JSON objects, only the first tool envelope is consumed and all later
objects are discarded (never queued or treated as results). A final with
trailing data is rejected. Server-owned Chat Run `activity` reports thinking,
tool work, protocol correction and receipt checking to the pending UI; it is
separate from `partial_content` and is never saved as the Specialist's reply.

### Model transport failures and zero-call execution state

Codex OAuth defaults to a 10-second connection timeout and 30 total request
attempts (first request included); the model response/read timeout remains 180 seconds. Explicit request
timeouts/attempt limits remain honored. Connecting, waiting for response, retry
and terminal failure emit credential-free progress: Chat uses Run activity and
Execution uses progress logs. Retry backoff grows from 1.5 seconds up to 5 seconds,
checks cancellation, and checks the execution pause gate before each attempt.
An in-flight connection reaches the next pause boundary within its connection
timeout; pauses do not restart the task or discard its tool receipts. These model
retries never replay an already executed Tool Call. Network/proxy settings are
unchanged; this is bounded failure handling, not an automatic network repair.
This policy is in the shared provider adapter: all Specialists, Project Chat,
Manage Chat and execution loops using Codex OAuth share it. HTTP 400/401/403 are
not retried; transport errors, HTTP 408/429 and server errors are retryable.
Retries preserve the exact current model input and never execute tools themselves.

Execution completion/failure/stop events carry the selected action's authoritative
Session summary, worker/roster identity and execution run ID even with zero Tool
Calls. Previous-run callbacks cannot overwrite a newer run. The task graph also
projects action lifecycle timestamps. The frontend reconciles action version,
run identity, time and lifecycle independently of Tool Call count; evidence is
merged only within the same run, and the Tool loop label uses the selected
action rather than the overall Session's idle/running state.

Formal analysis, parameter recomputation,
high-cost work, environment/network changes and substantial deliverable revisions
still use task contracts. Short comparisons/summaries of existing results do not.

## File safety and approval

- Paths stay in the bound project, excluding symlinks and hidden control paths.
- New files/copies are direct operations. Overwrite, move and trash return a
  server-owned pending operation, with exact arguments, content hash, source and
  destination fingerprints, Specialist chat scope and a 15-minute lifetime.
- Only the UI decision endpoint can approve. No LLM tool accepts approval flags.
  Stale files, changed pending content and wrong-scope requests are rejected.
- Chat shows a compact confirmation row and content preview for overwrite. Once
  confirmed it asks the same Specialist to read the actual receipt and continue.
- Overwrites are backed up; deletions go to a recoverable store. Restoring never
  silently overwrites a newer file. Whole task-folder move/delete delegates to
  Task Bundle lifecycle; active tasks and their outputs cannot be modified.
- Existing registered task-run outputs are preserved. Copy results to a new
  ordinary folder for edits; copied folders omit `task_card.json` to avoid
  duplicate card identities. Task statuses/acceptance are never forged by files.
- Per operation: at most 500 directory entries, 256 MiB transferred, 128 KiB text
  written. Larger operations must be explicitly split or use bulk-transfer tools.
- Observer records operation IDs, paths, hashes, results and approval outcomes,
  not another full copy of document contents. Receipts/backup data live under
  `.biolab/session_engine/project_file_ops`.

## Quick Exec enforcement

The whole-source absolute-path regex is removed. Bound host-root paths in Python
string tokens, R quoted strings and shell arguments normalize to the container
mount; suffix strings, labels and division are not treated as file accesses.
Computed/f-string paths are checked at runtime, not guessed or rewritten.
The existing side-effect validation remains, with a container-local launcher
enforcing actual reads through Linux Landlock: project data plus interpreter
dependencies, not other workspaces or project `.biolab` control files. Symlink
escapes remain denied. It enforces read-only filesystem access, blocking sockets and file
metadata mutation through seccomp, plus 60-second wall/CPU bounds, 2 GiB virtual
memory and 16 MiB scratch-file bounds. Writable scratch is private and removed
after execution. `/dev/null` remains writable for interpreter compatibility.
Unsupported kernels fail closed and direct the user to typed file operations.
No image rebuild, package installation or persistent environment change is needed.
Policy failures return `rejected`, not `requires_confirmation`; runtime failures
include the concrete interpreter/path error. The UI also labels legacy rejection
records honestly as rejected calls, independently of later successful file work.

## Host-mounted filesystem compatibility

Both `project_write_sandbox.py` (authorized task writes) and
`quick_exec_sandbox.py` (read-only inspection) pin each Landlock rule's `O_PATH`
handle until the foreground command exits. A sandboxed supervisor owns the
handles; interpreters and their children inherit the restrictions but not the
pre-opened descriptors. This avoids a reproduced Windows/WSL 9p problem where
closing a rule handle lets a later lookup create a different inode and falsely
reject an authorized path. This behavior is also described in the
[upstream 9p/Landlock investigation](https://www.spinics.net/lists/linux-security-module/msg66928.html).

The fix does not widen writable roots, change permissions, disable Landlock or
seccomp, change mount configuration, or depend on a Specialist ID/image. All
project-execution tools still use the server-selected current run directory;
raw inputs, earlier runs, other tasks and control files remain protected.
The supervisor closes handles on completion/error and preserves exit status.
The execution loop also injects the server-selected writable roots into the
Specialist context. Generated intermediate inputs belong inside that run, not
the shared project inputs directory. A conflicting confirmed output path must
be reported for plan correction, not silently rewritten or treated as permission
to bypass the boundary.

`tests/test_project_write_boundary.py` exercises Python, Shell, R (when installed),
children with `close_fds=True`, Quick Exec, and protected paths on both native
Docker storage and a disposable host bind mount. Run from the Docker host:
`TEST_PROJECT_BOUNDARY_DOCKER=1 .venv/bin/python -m pytest -q tests/test_project_write_boundary.py`.
Use `PROJECT_BOUNDARY_TEST_IMAGE` to repeat against any existing R-capable image;
only new labelled test containers/temporary fixtures are created and removed.

Tests: `test_project_chat_file_service.py`, `test_specialist_quick_exec_service.py`,
`test_specialist_chat_progress.py`, and opt-in
`TEST_QUICK_EXEC_DOCKER=1 ... test_quick_exec_sandbox.py` (disposable
container with no user project mounts). Existing task/query/Skill tests remain.
