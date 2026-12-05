# Specialist runtime environment and project write boundary

Project Task Agents use their project Specialist instance container, not the
reusable library's management container. All Task Units assigned to that instance
reuse its installed packages when they use the same R/Python environment.

The outer Runtime shell retains its existing initialization and verified tool
path discovery. The foreground Run supervisor starts a non-login child shell,
inheriting the current instance's PATH, R library and environment variables
instead of resetting them by loading login profiles again. Commands may still
explicitly activate or select another environment; no R/Conda path is hard-coded.

Project writes remain restricted by Landlock to the server-selected current Run
directory. Raw inputs, historical outputs, other tasks and project metadata stay
read-only. The environment, caches, temporary directories and `/dev/shm` are
writable. Metadata changes use a narrow seccomp notification supervisor: it pins
and checks the real target inode before emulating chmod/chown/timestamps. It never
continues an unchecked pointer syscall and never disables the project sandbox.
Unsupported kernels fail closed. Detached analysis processes remain prohibited.

Before project execution, missing R compiler commands get a verified GCC/G++
fallback in the container user's `.R/Makevars`; existing user configuration is
preserved. Only declared environment-changing shell tools take before/after
Python, R, Conda and system package inventories. Package-changing tools serialize
per instance across processes. Partial successful installations are recorded even
when the command fails. Changed R packages are load-checked; failed verification
is reported rather than claimed successful. Ordinary chat/read tools do not scan
packages.

Verified facts are stored in the instance's `.specialist/runtime_packages.json`,
with a compact managed section in `TOOLS.md` preserving user-written facts.
`Environment modified` stays set until explicit snapshot/sync. The original
Specialist Profile/image is never overwritten automatically.

Idle reaping stops tracked instance containers without removing them. This frees
CPU/RAM while preserving the writable package layer for the next start. Dirty
environments do not stay running indefinitely. Active Chat, foreground Task Runs
and paused Task Agents remain protected; authoritative MapCore Run activity is
checked alongside legacy sessions. Explicit image sync/replacement can recreate
a container and therefore still requires the existing user choice/snapshot flow.

## Native model session cache lifecycle

Claude Code and Codex model transports keep private resume caches. BioGPT's
Plan/Run/Tool Call records and Chat history remain authoritative and are never
deleted by cache maintenance. Native tools are disabled in these sessions.

Backend and runner each start an hourly cache scan, independent of container
idle reaping. Defaults: terminal Run caches expire after 7 days of inactivity;
Chat caches after 30 days; orphan temporary workdirs after 24 hours. Empty
temporary workdirs are removed at the end of each request and recreated at the
same path for resume. Paused/interrupted/nonterminal Runs, active native
requests, unknown ownership and unavailable SQL authority are protected.

`instance/native_model_sessions` stores provider/home/cwd ownership metadata,
host Run identity and all native IDs, including retired IDs from context
rebuilds. Cleanup uses the same cross-process lock as model requests. A bounded
set of 4096 permanent lock stripes avoids the unlink/waiter race without one
permanent lock file per Run. Claude cleanup touches only the exact owned
`projects/<encoded-cwd>/<session-id>.jsonl`; Codex uses `thread/read` to verify
cwd ownership, then `thread/delete` to remove the vendor's log and index.
Older Codex CLI versions without this API retain their native caches until an
upgrade; the reaper never edits vendor SQLite tables or deletes indexed logs
behind the CLI's back.
Credentials, other native CLI chats, project results and unexpected sidecars
are not removed. Symlinked paths are rejected; temporary cleanup is never a
recursive delete. Older cursors without ownership metadata are upgraded on
their next request, not guessed at by the reaper.

Configure `NATIVE_SESSION_REAPER_ENABLED`,
`NATIVE_SESSION_REAPER_INTERVAL_SECONDS`, `NATIVE_SESSION_RUN_TTL_SECONDS`,
`NATIVE_SESSION_CHAT_TTL_SECONDS` and `NATIVE_SESSION_WORKDIR_TTL_SECONDS` in
the backend/runner environment. After cache expiry, the next model request
rebuilds from saved BioGPT context; it does not rerun completed tools.

## Codex resumable request timeout and retry policy

Specialist Chat and Task Agent use the same resumable Codex transport. Each
model turn owns one shared budget: 10 seconds per upstream connection attempt,
30 upstream attempts including the first, 180 seconds without meaningful model
progress after connection, and a 900-second absolute deadline. Initialization
and reconnects no longer share the old fixed 180-second whole-turn cutoff.
The budget starts after acquiring the native conversation lock.

The bridge retries connection/TLS failures and temporary HTTP 408/429/5xx errors
before forwarding response headers. A 400/401/403/404 rejection is terminal and
reported separately from connection exhaustion, stalled replies and the total
deadline. No credential-bearing exception text is forwarded to progress logs.
If an SSE stream breaks, the native client owns stream recovery, but every
subsequent upstream POST consumes the same attempt counter and absolute deadline.
HTTP retry multiplication is disabled with `request_max_retries=0`; native
`stream_max_retries` is bounded, and `stream_idle_timeout_ms` lets the BioGPT
watchdog enforce meaningful-progress timing. These are the official
[Codex provider configuration parameters](https://learn.chatgpt.com/docs/config-file/config-reference).

Nonempty model text/reasoning-summary/argument deltas refresh the idle timer;
SSE comments, lifecycle notifications, empty deltas and CLI retry messages do
not. The watchdog polls while waiting on CLI stdout, so upstream heartbeats
cannot keep a stalled generation alive indefinitely. A completed response is
forwarded without waiting for upstream socket EOF. Pause/Cancel interrupt both
backoff and active transports. No retry executes a host Tool Call or resets a
Run. Existing native session isolation, cursor uncertainty handling, Claude
resume behavior and project-file protections are unchanged.

Configure `CODEX_MODEL_CONNECT_TIMEOUT_SECONDS`, `CODEX_MODEL_MAX_ATTEMPTS`,
`CODEX_MODEL_IDLE_TIMEOUT_SECONDS`, `CODEX_MODEL_TOTAL_TIMEOUT_SECONDS` in the
backend/runner environment. A per-call `timeout` overrides only the model-idle
limit, not the absolute deadline.

### Resume fingerprints, progress and shared settings

Tool-only assistant messages use a canonical empty-text fingerprint: missing,
null and empty content are equivalent only when the assistant has tool calls.
Nonempty text, arguments, call IDs, tool results and images remain strict.
Both native transports share this normalization. Uncertain/cancelled turns and
actual history edits still rebuild from BioGPT's authoritative context.

Meaningful Codex output changes activity from waiting to generating once per
attempt (not once per token); Claude Code emits the equivalent transition.
Chat activity retains round/attempt metadata and the UI shows elapsed time.
Neither status hints nor private model reasoning become assistant replies.

Existing settings reads never rewrite the file. Settings/secret mutations use
stable cross-process sidecar locks; partial proxy patches preserve omitted
fields. Settings UI saves send proxy fields only when intentionally changed,
so unrelated panel saves do not replay stale proxy switches. Configuration
changes log section names and boolean transitions, never credentials/URLs.
Invalid settings are reported without silently resetting to defaults. Network
failures never change the saved proxy toggle.

### Provider-specific tool response formats

The bound Codex app-server transport uses a closed `outputSchema` with a nested
`action` union: each advertised tool has its own structured `arguments` object,
not a JSON document encoded inside a string. Commands, R/Python code, quotes and
newlines are encoded once. Optional fields use nullable wire slots, which are
removed before dispatch unless the original field explicitly accepts null.
Open-ended metadata objects use recursive key/value entries on the Codex wire
and are decoded back into ordinary dictionaries before host validation.

Codex receives only its supported JSON Schema subset. Constraints such as
`uniqueItems` are still enforced by the original tool schema in BioGPT before
any operation executes. The schema-format version participates in the native
cursor fingerprint; a format upgrade rebuilds the private conversation once
from saved host history, without replaying completed tools.

Claude Code retains its resumable JSON-envelope transport. OpenAI-compatible
and Anthropic API routes retain their provider-native function-call formats;
unbound Codex OAuth Responses requests also retain function calls. The Codex
action envelope is not imposed on those providers. Both Specialist Chat and
Task Agent return the precise format error to the model for one correction,
retaining real tool receipts. Repeated invalid responses are reported as tool
format failures, not connection failures. No local quote guessing or partially
parsed tool execution is allowed. Native CLI tools remain disabled.

### Required dependency setup is authorized during a Run

The current Specialist Task Agent may install compatible dependencies needed by
the confirmed analysis without a separate Plan/approval, then load-check them
in the analysis interpreter and continue the same Run. An initial missing-package
check is not an installation failure. Generic "unavailable => blocked; do not
replace" wording means blocked after permitted setup/verification fails, not a
ban on installing the requested method's dependency. Explicit researcher
no-install/offline/version constraints remain authoritative. Changing the method,
scientific parameters or upgrading the entire environment is not authorized.

One shared policy is supplied to Chat planning and to the provider-neutral
execution loop, including custom message builders and resumed Runs. A new Plan
must not invent an immediate missing-package stop condition. Plan saving and
read-only Quick Exec do not install packages. Frozen historical records are not
rewritten. Tools that expose `environment_effect` declare it `changed` for every
installation/repair attempt, including failed attempts, to reuse their package lock, inventory diff,
load verification, environment ledger and managed TOOLS.md section. No saved
Profile/image is overwritten automatically; project write protection is unchanged.
