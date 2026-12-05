# Task Studio: isolated figure editing

Task Studio (`/studio`) is a project-bound editing surface, not a Research
Workspace Task Unit. It uses the shared provider adapters, strict Tool Call
protocol, cancellable model requests, and agent loop with an explicit Studio
tool allowlist. It does not inherit Workspace mutation tools or Chat cursors.

## File and runtime boundaries

- Existing project data is mounted read-only at `/workspace/project_data`.
- A Studio edit task lives at `<project-data>/studio/S001_<id>/`. Projects with
  `project_data/` use that data root; legacy projects use the project root.
- The task root is mounted read-only at `/workspace/studio`; only `scripts/`,
  `outputs/`, and `previews/` are separately mounted writable.
- `sources.json` and `history/` are platform-owned, not agent-writable. Studio
  messages, tool receipts, state and project binding live separately in
  `instance/studio/studio.sqlite`, not in Workspace's HiRes entities.
- Containers are independent, resource-limited (4 GB, 2 CPUs, 256 processes),
  have no Docker socket, no privileged mode and no SYS_ADMIN capability. The
  selected Specialist image supplies the environment, not its running container.
- Runtime Docker networking stays disabled. A per-task Unix-socket proxy allows
  public HTTP(S) package downloads through a loopback relay; it rejects local,
  LAN, metadata and reserved IPs, pins DNS results and never exposes the Docker
  socket or the operator's proxy credentials. Direct platform API calls remain
  unreachable. Model requests and read-only map tools run on the host.
  Compose mounts a Linux-native `studio_egress` volume for socket IPC (Windows
  project bind mounts cannot hold Unix sockets). It contains no research files.
- Each container probes its own R/Python/Conda executables before the first
  tool, appending missing binary directories without replacing the image's
  existing PATH. Explicit environment activation remains possible. R compiler
  preparation uses the same verified fallback as Workspace, in Studio only.
- Missing packages may be installed through `run_shell`; before/after package
  inventories and R load checks drive `Environment modified`, not model claims.
  The ledger lives in `instance/studio/environments`, never a project Profile.
- Environment offers **Save as new image** or explicit **Overwrite source image**.
  Overwrite checks the source image identity, creates a recoverable backup tag,
  and leaves running Workspace containers and all result files alone. Mounted
  project/Studio files and Studio proxy settings are excluded from the snapshot.
  Saves do not update Profile text files. Saved images can be selected for a new
  Studio edit task. Nothing is automatically promoted to the Specialist library.
- Stop cancels the model request and stops the isolated container, including its
  background processes. Partial Studio outputs and history are retained. At the
  end of each turn the container is stopped automatically, retaining its disk
  environment for a subsequent turn without occupying running memory/CPU. The
  container's PID 1 ignores SIGTERM, so it is stopped without a grace period.
- Interrupted backend processes are detected on task access using process start
  identity. They are not silently replayed. Refreshing/switching browser pages
  does not stop a live server-side turn. This covers a running turn, an
  environment save and a restore: an interrupted save returns the task to its
  previous status and leaves finished turns as they were; an interrupted restore
  is shown as interrupted and can be repeated. A finishing turn updates its own
  record by id and never the record of a newer turn.
- Task access checks the task's own project folder. It does not enumerate every
  project (that scan is cached for 15 s and used only by the project picker), so
  polling, file reads and model steps do not slow down with the number of projects.
- **Delete edit task** removes the task from the list and frees its container,
  private snapshots and egress folder. The Studio folder with its figures stays
  on disk and explicitly saved images are kept. Task numbers are not reused.

## Editing workflow

Choose a project, original PDF/figure, and environment. Ask for a change or mark
a rectangular region in a rendered page. The model can query HiRes read-only,
inspect project scripts/data, record source paths, write Studio scripts, run
R/Python/shell and inspect rendered PDF pages. Exact tool schemas are shared by
native and JSON transports. No Workspace plan/approval card is created.

`record_sources` accepts both project-relative paths and `/workspace/project_data/`
paths, rejects traversal and Studio paths, and checks existence before recording.
Other file tools use explicit mounted paths for original files; relative paths
refer to Studio. `finish_edit(completed)` requires output figures changed in this
turn and current `preview_figure` receipts. Discussion uses `answered`, blockers
use `blocked`, and a reply without a receipt uses `needs_attention`, not success.
Tool/provider failures retain partial files. These are technical output checks,
not an assertion that the visual style or scientific interpretation is correct.
Legacy chat-completed records without a verified edit receipt are displayed as
unverified; their original history and files are not rewritten or deleted.

Prefer code-based redraw and vector PDF export. Missing code/data must be
reported, never reconstructed as invented scientific evidence. The image used
for preview is a PNG; downloading a generated PDF downloads the actual PDF.

Only ordinary files count as Studio files. Symbolic links, hard links and special
files that a tool leaves in scripts/, outputs/ or previews/ are ignored by the
file list, snapshots and completion checks, are shown as a warning in the page,
cannot be delivered as outputs, and are removed by a restore. They no longer
make the task unreadable.

Rendered previews are marked `[preview_figure]`; the shared loop keeps only the
three most recent previews in the model context, as it does for `[view_image]`.
Previews are not listed among a turn's file changes.

The page polls a compact task view (tool output of older turns omitted) and
loads the complete record when Edit history is opened. Unexpected API errors are
returned as JSON.

Each turn backs up Studio files before editing. History can restore the task to
that snapshot; the current state is backed up first. Sources are referenced,
not copied wholesale. A changed-source notice is based on file metadata; small
file fingerprints are also recorded when read. This is not a frozen data
snapshot or a cryptographic guarantee against external edits.

Studio changes are excluded from Workspace file-watch events, startup/overflow
scans, artifact publication, task updates and goal acceptance. Studio history
is its own File Service namespace. The Files browser can still show its physical
folder. There is intentionally no automatic write-back/import to Workspace.

Old AI Chat records are left untouched; the new Studio endpoints do not reuse
the old arbitrary-writable-workspace execution route.

Completed Codex responses with no actionable result receive up to two bounded
continuation requests, retaining prior tool receipts. If still unusable, Studio
keeps the completed call count, current files and safe response-shape diagnostics.
A failed model response is not reported as if the whole turn executed no tools.
Map artifact queries by task number filter through producer identity, including
renamed/moved files; no matching task produces an empty result, never all artifacts.

## Checks

```
.venv/bin/python -m pytest tests/test_studio.py tests/test_studio_robustness.py \
  tests/test_mapcore_file_watch.py tests/test_worker_agent_loop_service.py \
  tests/test_tool_call_transport.py tests/test_model_probe_checks.py
STUDIO_DOCKER_TEST=1 .venv/bin/python -m pytest tests/test_studio.py
STUDIO_R_IMAGE=biolab_saved_239_robin:v2 .venv/bin/python -m pytest tests/test_studio_environment.py
cd front_archive && npm run typecheck && npm run build
```

The opt-in Docker test uses disposable project files and a disposable container;
it does not execute research analysis or call a paid model provider. PDF previews
require PyMuPDF (already pinned in requirements.txt).
